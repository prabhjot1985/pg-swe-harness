"""PR Review Agent: model call and validation (review-agent/spec.md §2-3).

:func:`review` returns validated, placed findings; publication is a sink's job
(:mod:`.sinks`). The agent never runs git, parses ASTs or queries vectors.
"""

from __future__ import annotations

import dataclasses
import hashlib
import logging
import re
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from harness.agents.contracts import (
    SEVERITY_RANK,
    ChangedFile,
    CodeContextPayload,
    ModelFinding,
    ReviewOutput,
    WikiGuardrailsPayload,
    review_output_schema,
)
from harness.agents.review import prompt
from harness.config import Settings
from harness.llm import ChatRequest, LLMError, Metered
from harness.tenant_settings import SEVERITIES, AgentSettings

log = logging.getLogger(__name__)


@dataclass
class Finding:
    finding_id: str
    file: str
    line_start: int
    line_end: int
    side: str
    category: str
    severity: str
    title: str
    body: str
    cited_rule_ids: list[int]
    code_snippet: str
    anchor_valid: bool
    posted_inline: bool = False
    github_comment_id: int | None = None

    def record(self) -> dict[str, Any]:
        """Shape stored in ``reviews.findings`` (spec.md §3, plus ``body`` so shadow
        findings, which are never posted, can be labelled; migration 0003)."""
        return {"finding_id": self.finding_id, "file": self.file,
                "line_start": self.line_start, "line_end": self.line_end, "side": self.side,
                "category": self.category, "severity": self.severity, "title": self.title,
                "body": self.body,
                "cited_rule_ids": self.cited_rule_ids, "posted_inline": self.posted_inline,
                "github_comment_id": self.github_comment_id}


@dataclass
class ReviewResult:
    head_sha: str
    summary: str
    findings: list[Finding] = field(default_factory=list)
    dropped: list[dict[str, Any]] = field(default_factory=list)  # trace only, never posted
    overflow_files: list[str] = field(default_factory=list)
    skipped: bool = False  # nothing to review: no model call

    @property
    def cited_rule_ids(self) -> list[int]:
        return sorted({r for f in self.findings for r in f.cited_rule_ids})

    def max_severity_rank(self) -> int | None:
        ranks = [SEVERITY_RANK[f.severity] for f in self.findings]
        return min(ranks) if ranks else None

    def blocks(self, block_severity: str) -> bool:
        """Any finding at or above ``delivery.block_severity`` (harness/review check)."""
        rank = self.max_severity_rank()
        return rank is not None and rank <= SEVERITY_RANK[block_severity]


# ---------------------------------------------------------------------------
# Validation (§3.1)
# ---------------------------------------------------------------------------

_WS = re.compile(r"\s+")
_LINE_MARK = re.compile(r"^[RL]\d+[+\- ] ?")


def _norm(text: str) -> str:
    return _WS.sub(" ", text).strip()


def file_text(f: ChangedFile) -> str:
    """Whitespace-normalized text a snippet may be quoted from: the diff without its
    +/-/space markers, plus the raw content (for summaries and truncated files)."""
    stripped = []
    for line in f.content.split("\n"):
        if line.startswith("@@") or line.startswith("\\"):
            continue
        stripped.append(line[1:] if line[:1] in "+- " else line)
    return _norm("\n".join(stripped)) + "\n" + _norm(f.content)


def snippet_found(snippet: str, f: ChangedFile) -> bool:
    lines = [_LINE_MARK.sub("", ln) for ln in snippet.split("\n")]
    s = _norm("\n".join(lines))
    return bool(s) and s in file_text(f)


def anchor_valid(f: ChangedFile, line_start: int, line_end: int, side: str) -> bool:
    if line_start < 1 or line_end < line_start:
        return False
    for h in f.diff_hunks:
        start, count = (h.new_start, h.new_lines) if side == "RIGHT" else (h.old_start,
                                                                           h.old_lines)
        if count > 0 and start <= line_start and line_end <= start + count - 1:
            return True
    return False


def finding_id(head_sha: str, f: ModelFinding) -> str:
    raw = "|".join([head_sha, f.file, str(f.line_start), str(f.line_end), f.category, f.title])
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def validate(output: ReviewOutput, code: CodeContextPayload, wiki: WikiGuardrailsPayload,
             *, max_inline: int) -> tuple[list[Finding], list[dict[str, Any]]]:
    files = {f.file_path: f for f in code.changed_files}
    known_rules = {r.rule_id for r in [*wiki.org_rules, *wiki.repo_rules]}
    kept: list[Finding] = []
    dropped: list[dict[str, Any]] = []
    seen_ids: dict[str, int] = {}
    for mf in output.findings:
        f = files.get(mf.file)
        if f is None:
            dropped.append({"file": mf.file, "title": mf.title, "reason": "file_not_in_diff"})
            continue
        if not snippet_found(mf.code_snippet, f):
            dropped.append({"file": mf.file, "title": mf.title, "reason": "snippet_not_found"})
            continue
        cited = sorted({r for r in mf.cited_rule_ids if r in known_rules})
        fid = finding_id(code.head_sha or "", mf)
        n = seen_ids.get(fid, 0) + 1
        seen_ids[fid] = n
        if n > 1:
            fid = f"{fid}-{n}"
        kept.append(Finding(
            finding_id=fid, file=mf.file, line_start=mf.line_start, line_end=mf.line_end,
            side=mf.side, category=mf.category, severity=mf.severity,
            title=prompt.sanitize(mf.title)[:200], body=prompt.sanitize(mf.body),
            cited_rule_ids=cited, code_snippet=mf.code_snippet,
            anchor_valid=anchor_valid(f, mf.line_start, mf.line_end, mf.side)))

    # Placement (§3.1 step 3).
    kept.sort(key=lambda x: (SEVERITY_RANK[x.severity], x.file, x.line_start, x.finding_id))
    inline = 0
    for x in kept:
        if x.anchor_valid and inline < max_inline:
            x.posted_inline = True
            inline += 1
    return kept, dropped


# ---------------------------------------------------------------------------
# Review (§2-3)
# ---------------------------------------------------------------------------

def build_request(*, settings: Settings, agent: AgentSettings, code: CodeContextPayload,
                  wiki: WikiGuardrailsPayload, title: str) -> ChatRequest:
    return ChatRequest(
        model=agent.review_model,
        system_blocks=[prompt.rubric(agent.prompt_version), prompt.org_block(wiki),
                       prompt.repo_block(wiki, code)],
        user=prompt.user_message(title=title, code=code),
        schema=review_output_schema(),
        max_tokens=settings.review_output_max_tokens,
        effort=settings.review_effort,
    )


async def review(*, settings: Settings, agent: AgentSettings, llm: Metered,
                 code: CodeContextPayload, wiki: WikiGuardrailsPayload, title: str
                 ) -> ReviewResult:
    head = code.head_sha or ""
    if not code.changed_files:
        return ReviewResult(head_sha=head, summary="", skipped=True)

    req = build_request(settings=settings, agent=agent, code=code, wiki=wiki, title=title)
    output: ReviewOutput | None = None
    error: str | None = None
    for _attempt in range(2):  # one retry with the validation error (§3)
        attempt_req = req if error is None else dataclasses.replace(
            req, user=req.user + "\n\n<previous_output_error>" + error[:1_000]
            + "</previous_output_error>\nReturn valid JSON this time.")
        try:
            output = ReviewOutput.model_validate(await llm.chat(attempt_req))
            break
        except (ValidationError, LLMError) as exc:
            if isinstance(exc, LLMError) and "invalid JSON" not in str(exc):
                raise
            error = str(exc)
    if output is None:
        raise LLMError(f"review output failed validation twice: {error}")

    findings, dropped = validate(output, code, wiki, max_inline=agent.max_inline_comments)
    if dropped:
        log.info("review findings dropped",
                 extra={"count": len(dropped), "reasons": sorted({d["reason"] for d in dropped})})
    return ReviewResult(head_sha=head, summary=prompt.sanitize(output.summary),
                        findings=findings, dropped=dropped,
                        overflow_files=list(code.overflow_files))


def severity_at_least(severity: str, threshold: str) -> bool:
    return SEVERITIES.index(severity) >= SEVERITIES.index(threshold)
