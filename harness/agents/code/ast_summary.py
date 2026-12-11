"""Tree-sitter structural summaries for oversized files (code-agent/spec.md §3.3).

Parsing happens in memory with a 500 ms cutoff per file. Grammars ship as
per-language wheels; a language without one (or a parse that times out)
returns ``None`` and the caller falls back to ``truncated``.
"""

from __future__ import annotations

import importlib
import logging
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import PurePosixPath

log = logging.getLogger(__name__)

PARSE_TIMEOUT_S = 0.5
MAX_DEPTH = 4
MAX_ENTRIES = 20_000       # traversal safety cap; rendering has its own budget
MAX_SUMMARY_CHARS = 32_000  # ~8k tokens, the AST threshold

# extension -> (module, attribute returning the language pointer)
_GRAMMARS: dict[str, tuple[str, str]] = {
    ".py": ("tree_sitter_python", "language"),
    ".pyi": ("tree_sitter_python", "language"),
    ".js": ("tree_sitter_javascript", "language"),
    ".jsx": ("tree_sitter_javascript", "language"),
    ".mjs": ("tree_sitter_javascript", "language"),
    ".cjs": ("tree_sitter_javascript", "language"),
    ".ts": ("tree_sitter_typescript", "language_typescript"),
    ".tsx": ("tree_sitter_typescript", "language_tsx"),
    ".go": ("tree_sitter_go", "language"),
    ".java": ("tree_sitter_java", "language"),
    ".rs": ("tree_sitter_rust", "language"),
}

_DEF_HINTS = ("function", "method", "class", "struct", "interface", "impl", "trait", "enum",
              "type_declaration", "type_alias", "module", "constructor", "lexical_declaration",
              "const_declaration", "var_declaration")
_IMPORT_HINTS = ("import", "use_declaration", "package_clause", "package_declaration")


@lru_cache(maxsize=32)
def _language(ext: str):
    spec = _GRAMMARS.get(ext)
    if spec is None:
        return None
    try:
        import tree_sitter

        module = importlib.import_module(spec[0])
        return tree_sitter.Language(getattr(module, spec[1])())
    except Exception:  # grammar not installed or ABI mismatch
        log.warning("tree-sitter grammar unavailable", extra={"ext": ext})
        return None


def supported(path: str) -> bool:
    return _language(PurePosixPath(path).suffix.lower()) is not None


@dataclass
class Symbol:
    kind: str
    signature: str
    start: int  # 1-based
    end: int
    depth: int
    touched: bool


def _parse(source: bytes, language):
    import tree_sitter

    parser = tree_sitter.Parser(language)
    deadline = time.monotonic() + PARSE_TIMEOUT_S
    # The progress callback (our timeout) only applies to the chunked-read form.
    return parser.parse(lambda offset, _point: source[offset:offset + 65536],
                        progress_callback=lambda *_: time.monotonic() > deadline)


def _signature(node, source: bytes) -> str:
    text = source[node.start_byte:node.end_byte].decode("utf-8", "replace")
    first = text.split("\n", 1)[0].strip()
    # Keep multi-line parameter lists readable: join until the body opens.
    if first.count("(") > first.count(")"):
        lines = text.split("\n")
        acc = [first]
        for line in lines[1:8]:
            acc.append(line.strip())
            joined = " ".join(acc)
            if joined.count("(") <= joined.count(")"):
                break
        first = " ".join(acc)
    return first[:240]


def outline(path: str, source: bytes, touched_lines: set[int] | None = None
            ) -> tuple[list[str], list[Symbol]] | None:
    """Return ``(imports, symbols)``, or ``None`` when no grammar or the parse timed out."""
    language = _language(PurePosixPath(path).suffix.lower())
    if language is None:
        return None
    tree = _parse(source, language)
    if tree is None:
        return None
    touched_lines = touched_lines or set()
    imports: list[str] = []
    symbols: list[Symbol] = []

    def visit(node, depth: int) -> None:
        if len(symbols) >= MAX_ENTRIES:
            return
        t = node.type
        if depth <= 1 and any(h in t for h in _IMPORT_HINTS):
            imports.append(source[node.start_byte:node.end_byte].decode("utf-8", "replace")
                           .split("\n", 1)[0][:200])
            return
        is_def = (node.is_named and any(h in t for h in _DEF_HINTS)
                  and not t.endswith(("_body", "_heritage")))
        start, end = node.start_point[0] + 1, node.end_point[0] + 1
        if is_def:
            hit = any(start <= ln <= end for ln in touched_lines)
            symbols.append(Symbol(t, _signature(node, source), start, end, depth, hit))
        if depth < MAX_DEPTH:
            for child in node.named_children:
                visit(child, depth + (1 if is_def else 0))

    for child in tree.root_node.named_children:
        visit(child, 0)
    return imports, symbols


def render_summary(path: str, source: bytes, touched_lines: set[int], diff_tokens: int,
                   max_chars: int = MAX_SUMMARY_CHARS) -> str | None:
    """Text for ``representation = 'ast_summary'``: imports, top-level declarations,
    and every symbol the diff touches (code-agent/spec.md §3.3).

    Touched symbols are always kept; untouched top-level declarations fill the rest of
    the budget, in file order."""
    result = outline(path, source, touched_lines)
    if result is None:
        return None
    imports, symbols = result
    head = [f"# Structural summary of {path} (diff of ~{diff_tokens} tokens was too large)"]
    if imports:
        head.append("## Imports")
        head.extend(f"  {i}" for i in imports[:60])
    head.append("## Declarations (* = touched by this diff)")

    def line(s: Symbol) -> str:
        return f"{'*' if s.touched else ' '} {'  ' * s.depth}L{s.start}-{s.end} {s.signature}"

    used = sum(len(x) + 1 for x in head) + sum(len(line(s)) + 1 for s in symbols if s.touched)
    keep: set[int] = set()
    omitted = 0
    for i, s in enumerate(symbols):
        if s.touched:
            keep.add(i)
        elif s.depth == 0:
            cost = len(line(s)) + 1
            if used + cost <= max_chars:
                keep.add(i)
                used += cost
            else:
                omitted += 1
    body = [line(s) for i, s in enumerate(symbols) if i in keep]
    if omitted:
        body.append(f"  … {omitted} more untouched top-level declarations omitted")
    return "\n".join(head + body)


def symbol_names(path: str, source: bytes, touched_lines: set[int]) -> list[str]:
    """Names of touched symbols, for the neighbor-retrieval query (§3.4 step 2)."""
    result = outline(path, source, touched_lines)
    if result is None:
        return []
    names = []
    for s in result[1]:
        if s.touched:
            head = s.signature.split("(", 1)[0].split("{", 1)[0].split(":", 1)[0]
            names.append(head.split()[-1] if head.split() else head)
    return names[:20]
