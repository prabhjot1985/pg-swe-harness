"""Mine fix-reversal candidates for the review golden set (spec.md §11, BUILD_PLAN M1).

A fix commit ``F`` changes or deletes lines that an earlier commit ``B`` introduced.
Reversing the fix gives a review case: the PR is ``B^..B`` (the change that introduced
the bug), and the expected findings are the lines of ``B`` that ``F`` later fixed.

Lines are traced with ``git blame`` on ``F^``; porcelain blame gives each line's number
in ``B`` itself, so the anchors are exact for ``B``'s diff. Pure additions in ``F``
(a missing check) have no old lines to blame and are skipped.

Every candidate is written with ``"curation": {"status": "candidate"}``. The loader
skips candidates, so nothing reaches the gate until a maintainer has checked the
category, severity and line ranges, set the status to ``"accepted"``, and moved the
file into a suite directory. Case files hold only paths, SHAs and line numbers: they
never copy code out of the repository.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

FIX_RE = re.compile(r"\b(fix(e[sd])?|bug(fix)?|hotfix|regression|patch(ed)?|crash|leak)\b",
                    re.IGNORECASE)
# Fixes that are not bugs a reviewer should have caught.
NOISE_RE = re.compile(
    r"\b(typo|lint|format(ting)?|style|whitespace|docs?|readme|changelog|comment|"
    r"flak(y|e)|test(s)?|ci|build|deps?|dependenc(y|ies)|bump|version|merge)\b",
    re.IGNORECASE)

CATEGORY_HINTS: list[tuple[str, re.Pattern]] = [
    ("security", re.compile(
        r"\b(secur|inject|xss|csrf|ssrf|auth|permission|secret|token|password|credential|"
        r"tenant|leak(ed)? data|sanitiz|escap|traversal|privilege|cve)\w*", re.IGNORECASE)),
    ("observability", re.compile(
        r"\b(log(ging)?|metric|trac(e|ing)|alert|monitor|telemetry|swallow|silent(ly)?)\b",
        re.IGNORECASE)),
]

CODE_SUFFIXES = {".py", ".js", ".jsx", ".ts", ".tsx", ".go", ".java", ".rs", ".rb", ".kt",
                 ".cs", ".c", ".cc", ".cpp", ".h", ".hpp", ".php", ".scala", ".swift", ".sql"}
TEST_PATH_RE = re.compile(r"(^|/)(tests?|__tests__|spec|testdata|fixtures?)(/|$)|"
                          r"(_test\.\w+|\.test\.\w+|\.spec\.\w+|^test_[^/]*)$")
HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@")


@dataclass
class MineOptions:
    since: str | None = None          # passed to git log --since
    max_commits: int = 2000           # fix commits examined, newest first
    max_bug_files: int = 15           # the bug commit must be PR-sized
    max_bug_lines: int = 600
    max_age_days: int = 365           # the fix must land within this window of the bug
    min_lines: int = 1                # blamed lines needed to keep a candidate


@dataclass
class Candidate:
    name: str
    data: dict[str, Any]
    skipped_reason: str | None = None


@dataclass
class MineReport:
    examined: int = 0
    candidates: list[Candidate] = field(default_factory=list)
    skipped: Counter = field(default_factory=Counter)


def _git(repo: Path, *args: str) -> str:
    env = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
           "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}
    return subprocess.run(["git", "-C", str(repo), *args], env=env, check=True,
                          capture_output=True, text=True, errors="replace").stdout


def is_fix(subject: str) -> bool:
    if not FIX_RE.search(subject):
        return False
    # "fix tests", "fix typo": a noise word in the subject disqualifies it.
    return not NOISE_RE.search(subject)


def guess_category(text: str) -> str:
    for category, pattern in CATEGORY_HINTS:
        if pattern.search(text):
            return category
    return "logic"


def is_reviewable_path(path: str) -> bool:
    return Path(path).suffix.lower() in CODE_SUFFIXES and not TEST_PATH_RE.search(path)


def old_line_ranges(diff: str) -> dict[str, list[tuple[int, int]]]:
    """Old-side ``(start, end)`` ranges of changed or deleted lines per file, from a
    ``-U0`` diff. Pure additions (old count 0) are left out."""
    out: dict[str, list[tuple[int, int]]] = defaultdict(list)
    path = None
    for line in diff.splitlines():
        if line.startswith("--- "):
            path = line[6:] if line.startswith("--- a/") else None
        elif line.startswith("@@") and path:
            m = HUNK_RE.match(line)
            if not m:
                continue
            start, count = int(m.group(1)), int(m.group(2) or "1")
            if count:
                out[path].append((start, start + count - 1))
    return out


def blame_origins(repo: Path, rev: str, path: str, ranges: list[tuple[int, int]]
                  ) -> list[tuple[str, str, int]]:
    """``(commit, path in that commit, line number in that commit)`` for each line."""
    args = ["blame", "--porcelain", "-w"]
    for a, b in ranges:
        args += ["-L", f"{a},{b}"]
    try:
        text = _git(repo, *args, rev, "--", path)
    except subprocess.CalledProcessError:
        return []
    out = []
    current: dict[str, Any] = {}
    filenames: dict[str, str] = {}
    for line in text.splitlines():
        if line.startswith("\t"):
            sha = current["sha"]
            out.append((sha, filenames.get(sha, path), current["orig"]))
            continue
        parts = line.split(" ")
        if len(parts[0]) == 40 and len(parts) >= 3 and parts[1].isdigit():
            current = {"sha": parts[0], "orig": int(parts[1])}
        elif parts[0] == "filename":
            filenames[current["sha"]] = line[len("filename "):]
    return out


def merge_ranges(lines: list[int], gap: int = 2) -> list[tuple[int, int]]:
    """Merge line numbers into ranges, bridging gaps of at most ``gap`` lines."""
    out: list[tuple[int, int]] = []
    for n in sorted(set(lines)):
        if out and n - out[-1][1] <= gap:
            out[-1] = (out[-1][0], n)
        else:
            out.append((n, n))
    return out


def _commit_meta(repo: Path, sha: str) -> dict[str, Any]:
    raw = _git(repo, "show", "-s", "--format=%H%x00%P%x00%ct%x00%s%x00%b", sha)
    full, parents, ts, subject, body = (raw.rstrip("\n").split("\x00") + [""] * 5)[:5]
    return {"sha": full, "parents": parents.split(), "time": int(ts), "subject": subject,
            "body": body.strip()}


def _diff_size(repo: Path, base: str, head: str) -> tuple[int, int]:
    files = lines = 0
    for row in _git(repo, "diff", "--numstat", base, head).splitlines():
        added, deleted, _ = row.split("\t", 2)
        files += 1
        if added != "-":
            lines += int(added) + int(deleted)
    return files, lines


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:50] or "case"


def mine_commit(repo: Path, fix_sha: str, opts: MineOptions, repo_uri: str) -> Candidate:
    fix = _commit_meta(repo, fix_sha)
    name = f"{_slug(fix['subject'])}_{fix['sha'][:8]}"
    if len(fix["parents"]) != 1:
        return Candidate(name, {}, "merge_or_root")
    parent = fix["parents"][0]
    ranges = {p: r for p, r in old_line_ranges(
        _git(repo, "diff", "-U0", "--no-color", "--no-renames", parent, fix["sha"])).items()
        if is_reviewable_path(p)}
    if not ranges:
        return Candidate(name, {}, "no_changed_code_lines")

    origins: list[tuple[str, str, int]] = []
    for path, rs in ranges.items():
        origins += blame_origins(repo, parent, path, rs)
    origins = [o for o in origins if set(o[0]) != {"0"}]
    if not origins:
        return Candidate(name, {}, "no_blame")
    bug_sha, _ = Counter(o[0] for o in origins).most_common(1)[0]
    bug = _commit_meta(repo, bug_sha)
    if len(bug["parents"]) != 1:
        return Candidate(name, {}, "bug_commit_is_merge_or_root")
    if fix["time"] - bug["time"] > opts.max_age_days * 86400:
        return Candidate(name, {}, "bug_too_old")
    n_files, n_lines = _diff_size(repo, bug["parents"][0], bug["sha"])
    if n_files > opts.max_bug_files or n_lines > opts.max_bug_lines:
        return Candidate(name, {}, "bug_commit_too_large")

    by_file: dict[str, list[int]] = defaultdict(list)
    for sha, path, line in origins:
        if sha == bug_sha:
            by_file[path].append(line)
    if sum(len(v) for v in by_file.values()) < opts.min_lines:
        return Candidate(name, {}, "too_few_lines")

    category = guess_category(f"{fix['subject']}\n{fix['body']}")
    expected = [{"file": path, "line_start": a, "line_end": b, "category": category,
                 "severity": "medium"}
                for path in sorted(by_file) for a, b in merge_ranges(by_file[path])]
    data = {
        "title": bug["subject"],
        "fixture": {"type": "git", "repo": repo_uri, "base": bug["parents"][0],
                    "head": bug["sha"]},
        "code_neighbors": [],
        "org_rules": [],
        "repo_rules": [],
        "expected_findings": expected,
        "curation": {
            "status": "candidate",
            "fix_commit": fix["sha"],
            "fix_subject": fix["subject"],
            "category_guess": category,
            "bug_commit_size": {"files": n_files, "lines": n_lines},
            "checklist": [
                "the fix commit fixes a real defect a reviewer could have caught in the "
                "bug commit's diff",
                "category and severity are right for each expected finding",
                "line ranges point at the defect, not at incidental edits the fix also made",
                "the fixture repo is ours or permissively licensed (spec.md §11)",
            ],
        },
    }
    return Candidate(name, data)


def mine(repo: Path, opts: MineOptions | None = None) -> MineReport:
    opts = opts or MineOptions()
    repo = repo.resolve()
    repo_uri = repo.as_uri()
    args = ["log", "--no-merges", "--format=%H%x00%s"]
    if opts.since:
        args.append(f"--since={opts.since}")
    report = MineReport()
    seen_bugs: set[str] = set()
    for row in _git(repo, *args).splitlines():
        sha, _, subject = row.partition("\x00")
        if not is_fix(subject):
            continue
        if report.examined >= opts.max_commits:
            break
        report.examined += 1
        cand = mine_commit(repo, sha, opts, repo_uri)
        if cand.skipped_reason:
            report.skipped[cand.skipped_reason] += 1
            continue
        head = cand.data["fixture"]["head"]
        if head in seen_bugs:  # two fixes for one bug: keep the newest
            report.skipped["duplicate_bug_commit"] += 1
            continue
        seen_bugs.add(head)
        report.candidates.append(cand)
    return report


def write_candidates(report: MineReport, out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for cand in report.candidates:
        path = out_dir / f"{cand.name}.json"
        if path.exists():  # never overwrite a file a curator may have edited
            continue
        path.write_text(json.dumps(cand.data, indent=2) + "\n")
        written.append(path)
    return written
