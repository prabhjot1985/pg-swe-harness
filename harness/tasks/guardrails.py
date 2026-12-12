"""Diff guardrails (task-orchestrator/spec.md §7.2), run by the worker before any push.

They are authoritative: nothing the sandbox reported is trusted. The input is a bare
workspace that holds the run's ``start_sha`` and the agent's ``head_sha`` (unbundled).
"""

from __future__ import annotations

import math
import re
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from harness.agents.code.diff import is_pruned
from harness.agents.code.workspace import Workspace
from harness.tenant_settings import TaskSettings

MARKER_START = "<!-- pg-swe-harness:instructions:start -->"
MARKER_END = "<!-- pg-swe-harness:instructions:end -->"
INSTRUCTION_FILES = ("CLAUDE.md", "AGENTS.md", "GEMINI.md", ".openhands/microagents/repo.md")
_SECTION = re.compile(r"\n*" + re.escape(MARKER_START) + r".*?" + re.escape(MARKER_END)
                      + r"\n?", re.DOTALL)

HARNESS_IDENT = {"GIT_AUTHOR_NAME": "pg-swe-harness", "GIT_AUTHOR_EMAIL": "harness@invalid",
                 "GIT_COMMITTER_NAME": "pg-swe-harness",
                 "GIT_COMMITTER_EMAIL": "harness@invalid"}

# Secret patterns over added lines. Matched values are never returned or logged.
SECRET_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("aws_access_key", re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{60,})")),
    ("private_key", re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----")),
    ("slack_token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    ("openai_key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{32,}")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("stripe_key", re.compile(r"\b[sr]k_live_[0-9A-Za-z]{20,}")),
]
_ASSIGNED = re.compile(
    r"(?i)(secret|passw(or)?d|token|api[_-]?key|access[_-]?key|credential)[\w.-]*"
    r"\s*[:=]\s*['\"]([^'\"\s]{16,})['\"]")

TEST_FILE = re.compile(r"(^|/)(tests?|__tests__|spec)/|(^|/)test_[^/]+$|_test\.\w+$|"
                       r"\.(test|spec)\.\w+$")
TEST_CONFIG = re.compile(r"(^|/)(pytest\.ini|tox\.ini|conftest\.py|setup\.cfg|"
                         r"(jest|vitest|karma|playwright)\.config\.\w+|\.mocharc[\w.]*|"
                         r"phpunit\.xml(\.dist)?)$")
SKIP_MARKERS = re.compile(
    r"@pytest\.mark\.(skip|xfail)|pytest\.skip\(|@unittest\.skip|\b(it|describe|test)\.skip\(|"
    r"\bx(it|describe)\(|\bt\.Skip(Now)?\(|@Disabled\b|@Ignore\b|#\[ignore\]")


@dataclass
class Outcome:
    verdict: str                 # 'ok' | 'rejected' | 'no_changes'
    head_sha: str                # after stripping the harness section
    reason: str | None = None    # 'guardrail:<name>' when rejected
    details: list[str] = field(default_factory=list)  # paths/patterns; never secret values
    flags: list[str] = field(default_factory=list)    # allowed, but called out in the PR
    files: int = 0
    lines: int = 0
    stripped: bool = False

    def as_json(self) -> dict:
        return {"verdict": self.verdict, "reason": self.reason, "details": self.details,
                "flags": self.flags, "files": self.files, "lines": self.lines,
                "stripped_instructions": self.stripped, "head_sha": self.head_sha}


def strip_section(text: str) -> str:
    return _SECTION.sub("\n", text).rstrip("\n") + ("\n" if text.strip() else "")


def _entropy(s: str) -> float:
    counts = Counter(s)
    return -sum(c / len(s) * math.log2(c / len(s)) for c in counts.values())


def scan_secrets(added: list[tuple[str, int, str]]) -> list[str]:
    """``(path, line, text)`` of added lines -> ``'path:line:pattern'`` hits."""
    hits = []
    for path, line, text in added:
        for name, pattern in SECRET_PATTERNS:
            if pattern.search(text):
                hits.append(f"{path}:{line}:{name}")
                break
        else:
            m = _ASSIGNED.search(text)
            if m and _entropy(m.group(3)) >= 3.5:
                hits.append(f"{path}:{line}:high_entropy_assignment")
    return hits


def added_lines(diff: str) -> list[tuple[str, int, str]]:
    out, path, line = [], None, 0
    for raw in diff.split("\n"):
        if raw.startswith("+++ "):
            path = raw[6:] if raw.startswith("+++ b/") else None
        elif raw.startswith("@@"):
            m = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)", raw)
            line = int(m.group(1)) if m else 0
        elif raw.startswith("+") and path:
            out.append((path, line, raw[1:]))
            line += 1
        elif raw.startswith(" "):
            line += 1
    return out


async def _strip_instructions(ws: Workspace, start: str, head: str) -> str:
    """Commit removing the harness section from instruction files, if any is present."""
    edits: dict[str, str | None] = {}
    for path in INSTRUCTION_FILES:
        new = await ws.read(head, path)
        if new is None or MARKER_START.encode() not in new:
            continue
        old = await ws.read(start, path)
        stripped = strip_section(new.decode("utf-8", "replace"))
        if old is not None and stripped == strip_section(old.decode("utf-8", "replace")):
            edits[path] = old.decode("utf-8", "replace")
        elif old is None and not stripped.strip():
            edits[path] = None  # the file existed only to carry the section
        else:
            edits[path] = stripped
    if not edits:
        return head
    with tempfile.TemporaryDirectory(prefix="harness-strip-") as tmp:
        # A throwaway index and (empty) work tree: the workspace itself is bare.
        (Path(tmp) / "wt").mkdir()
        env = {**HARNESS_IDENT, "GIT_INDEX_FILE": str(Path(tmp) / "index"),
               "GIT_WORK_TREE": str(Path(tmp) / "wt")}
        await ws.git("read-tree", head, extra_env=env)
        for path, content in edits.items():
            if content is None:
                await ws.git("update-index", "--force-remove", path, extra_env=env)
                continue
            blob_file = Path(tmp) / "blob"  # outside the work tree
            blob_file.write_text(content)
            blob = (await ws.git("hash-object", "-w", str(blob_file))).decode().strip()
            await ws.git("update-index", "--add", "--cacheinfo", f"100644,{blob},{path}",
                         extra_env=env)
        tree = (await ws.git("write-tree", extra_env=env)).decode().strip()
        commit = await ws.git("commit-tree", tree, "-p", head, "-m",
                              "chore: remove harness instructions", extra_env=env)
        return commit.decode().strip()


async def check(ws: Workspace, *, start_sha: str, head_sha: str, ts: TaskSettings) -> Outcome:
    # Only commits descending from start_sha (no grafted or unrelated history).
    proc_ok = await _is_ancestor(ws, start_sha, head_sha)
    all_commits = (await ws.git("rev-list", f"{start_sha}..{head_sha}")).split()
    descending = (await ws.git("rev-list", "--ancestry-path",
                               f"{start_sha}..{head_sha}")).split()
    if not proc_ok or set(all_commits) != set(descending):
        return Outcome("rejected", head_sha, "guardrail:unrelated_history")

    head = await _strip_instructions(ws, start_sha, head_sha)
    out = Outcome("ok", head, stripped=head != head_sha)

    numstat = (await ws.git("diff", "--numstat", "-z", "--no-renames", start_sha, head)
               ).decode("utf-8", "replace")
    changes: list[tuple[str, int]] = []
    for entry in numstat.split("\0"):
        if not entry:
            continue
        added, deleted, path = entry.split("\t", 2)
        lines = 0 if added == "-" else int(added) + int(deleted)
        changes.append((path, lines))
    if not changes:
        out.verdict, out.reason = "no_changes", "no_changes"
        return out
    out.files, out.lines = len(changes), sum(n for _, n in changes)

    forbidden = sorted(p for p, _ in changes if is_pruned(p, ts.forbidden_paths))
    if forbidden:
        return _reject(out, "forbidden_path", forbidden)
    if out.files > ts.max_changed_files or out.lines > ts.max_changed_lines:
        return _reject(out, "size", [f"{out.files} files, {out.lines} lines (limits "
                                     f"{ts.max_changed_files}, {ts.max_changed_lines})"])

    diff = (await ws.git("diff", "--no-ext-diff", "--no-textconv", "--no-color", "-U0",
                         "--no-renames", start_sha, head)).decode("utf-8", "replace")
    added = added_lines(diff)
    secrets = scan_secrets(added)
    if secrets:
        return _reject(out, "secret", secrets)

    status = (await ws.git("diff", "--name-status", "-z", "--no-renames", start_sha, head)
              ).decode("utf-8", "replace").split("\0")
    deleted = [status[i + 1] for i in range(0, len(status) - 1, 2) if status[i] == "D"]
    removed_tests = sorted(p for p in deleted if TEST_FILE.search(p))
    if removed_tests:
        out.flags.append("test files deleted: " + ", ".join(removed_tests[:10]))
    skips = sorted({f"{p}:{n}" for p, n, text in added if SKIP_MARKERS.search(text)})
    if skips:
        out.flags.append("skip markers added: " + ", ".join(skips[:10]))
    configs = sorted(p for p, _ in changes if TEST_CONFIG.search(p))
    if any(p == "pyproject.toml" or p.endswith("/pyproject.toml") for p, _ in changes) and any(
            "pytest" in text for p, _, text in added if p.endswith("pyproject.toml")):
        configs.append("pyproject.toml [tool.pytest]")
    if configs:
        out.flags.append("test configuration changed: " + ", ".join(configs[:10]))
    return out


async def _is_ancestor(ws: Workspace, a: str, b: str) -> bool:
    """Whether ``a`` is reachable from ``b`` (no commits of ``a`` missing from ``b``)."""
    out = await ws.git("rev-list", "--count", f"{b}..{a}", check=False)
    return out.strip() == b"0"


def _reject(out: Outcome, name: str, details: list[str]) -> Outcome:
    out.verdict, out.reason, out.details = "rejected", f"guardrail:{name}", details[:20]
    return out
