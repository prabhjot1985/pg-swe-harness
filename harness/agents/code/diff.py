"""Unified-diff parsing, hunk extraction and prune patterns (code-agent/spec.md §3.2).

Hunk numbers come straight from git's ``@@ -a,b +c,d @@`` headers, which are the
numbers GitHub uses to accept or reject review-comment anchors.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache

from harness.agents.contracts import DiffHunk

_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")


@dataclass
class FileDiff:
    path: str
    previous_path: str | None = None
    change_type: str = "modified"  # added | modified | renamed | deleted
    binary: bool = False
    content: str = ""              # hunks only (from the first @@ line)
    hunks: list[DiffHunk] = field(default_factory=list)
    hunk_headers: list[str] = field(default_factory=list)  # context after the second @@


def _unquote(path: str) -> str:
    """Undo git's C-style quoting of unusual paths."""
    if len(path) >= 2 and path[0] == '"' and path[-1] == '"':
        raw = path[1:-1].encode("latin-1", "backslashreplace").decode("unicode_escape")
        return raw.encode("latin-1").decode("utf-8", "replace")
    return path


def _strip_prefix(path: str) -> str | None:
    path = _unquote(path)
    if path == "/dev/null":
        return None
    return path[2:] if path[:2] in ("a/", "b/") else path


def parse_diff(text: str) -> list[FileDiff]:
    files: list[FileDiff] = []
    cur: FileDiff | None = None
    body: list[str] = []
    in_hunks = False

    def flush() -> None:
        if cur is not None:
            cur.content = "\n".join(body)
            files.append(cur)

    for line in text.split("\n"):
        if line.startswith("diff --git "):
            flush()
            body, in_hunks = [], False
            # Best-effort path from the header; ---/+++ or rename lines refine it.
            m = re.match(r'^diff --git (".*?"|\S+) (".*?"|\S+)$', line)
            path = _strip_prefix(m.group(2)) if m else line.rsplit(" b/", 1)[-1]
            cur = FileDiff(path=path or "")
            continue
        if cur is None:
            continue
        if not in_hunks:
            if line.startswith("new file mode"):
                cur.change_type = "added"
            elif line.startswith("deleted file mode"):
                cur.change_type = "deleted"
            elif line.startswith("rename from "):
                cur.previous_path = _unquote(line[len("rename from "):])
                cur.change_type = "renamed"
            elif line.startswith("rename to "):
                cur.path = _unquote(line[len("rename to "):])
            elif line.startswith("Binary files ") or line == "GIT binary patch":
                cur.binary = True
            elif line.startswith("--- "):
                old = _strip_prefix(line[4:].split("\t")[0])
                if old is None:
                    cur.change_type = "added"
            elif line.startswith("+++ "):
                new = _strip_prefix(line[4:].split("\t")[0])
                if new is None:
                    cur.change_type = "deleted"
                elif cur.change_type != "deleted":
                    cur.path = new
        m = _HUNK.match(line)
        if m:
            in_hunks = True
            cur.hunks.append(DiffHunk(
                old_start=int(m.group(1)),
                old_lines=int(m.group(2)) if m.group(2) is not None else 1,
                new_start=int(m.group(3)),
                new_lines=int(m.group(4)) if m.group(4) is not None else 1,
            ))
            ctx = m.group(5).strip()
            if ctx:
                cur.hunk_headers.append(ctx)
        if in_hunks:
            body.append(line)
    flush()
    for f in files:
        # A trailing empty line comes from the final newline of git's output.
        f.content = f.content.rstrip("\n")
    return files


def changed_new_lines(diff: FileDiff) -> set[int]:
    """New-side line numbers of added lines (for AST "touched symbol" detection)."""
    lines: set[int] = set()
    new_no = 0
    for line in diff.content.split("\n"):
        m = _HUNK.match(line)
        if m:
            new_no = int(m.group(3))
            continue
        if line.startswith("+"):
            lines.add(new_no)
            new_no += 1
        elif line.startswith("-") or line.startswith("\\"):
            continue
        else:
            new_no += 1
    return lines


def split_hunks(content: str) -> list[str]:
    hunks: list[list[str]] = []
    for line in content.split("\n"):
        if line.startswith("@@"):
            hunks.append([line])
        elif hunks:
            hunks[-1].append(line)
    return ["\n".join(h) for h in hunks]


# ---------------------------------------------------------------------------
# Prune patterns
# ---------------------------------------------------------------------------

@lru_cache(maxsize=512)
def _glob_regex(pattern: str) -> re.Pattern[str]:
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("^" + "".join(out) + "$")


def is_pruned(path: str, patterns: tuple[str, ...] | list[str]) -> bool:
    return any(_glob_regex(p).match(path) for p in patterns)


def estimate_tokens(text: str) -> int:
    """4 characters per token when the review model's tokenizer is unavailable (§3.3)."""
    return (len(text) + 3) // 4
