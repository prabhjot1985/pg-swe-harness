"""Payloads exchanged between the agents.

* :class:`CodeContextPayload`: code-agent/spec.md §4
* :class:`WikiGuardrailsPayload`: wiki-agent/spec.md §4
* :class:`ReviewOutput`: review-agent/spec.md §3 (model output, before validation)
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class DiffHunk(BaseModel):
    old_start: int
    old_lines: int
    new_start: int
    new_lines: int


class ChangedFile(BaseModel):
    file_path: str
    previous_path: str | None = None
    change_type: Literal["added", "modified", "renamed", "deleted"]
    representation: Literal["diff", "ast_summary", "truncated", "none"]
    content: str = ""
    diff_hunks: list[DiffHunk] = Field(default_factory=list)
    token_count: int = 0


class PruneStats(BaseModel):
    files_in: int = 0
    files_pruned: int = 0
    ast_summarized: int = 0
    truncated: int = 0
    overflowed: int = 0
    tokens_saved: int = 0


class CodeNeighbor(BaseModel):
    file_path: str
    functional_summary: str
    similarity: float | None = None


class CodeContextPayload(BaseModel):
    installation_id: int
    repo_id: int
    pr_number: int | None = None
    head_sha: str | None = None
    merge_base_sha: str | None = None
    prune_stats: PruneStats = Field(default_factory=PruneStats)
    changed_files: list[ChangedFile] = Field(default_factory=list)
    overflow_files: list[str] = Field(default_factory=list)
    code_neighbors: list[CodeNeighbor] = Field(default_factory=list)
    retrieval_skipped_reason: Literal["not_ready", "partial_migration"] | None = None
    token_usage: dict[str, int] = Field(default_factory=lambda: {"embedding_tokens": 0})


class WikiRule(BaseModel):
    rule_id: int
    topic_category: str
    rule_description: str
    confidence: float
    similarity: float | None = None


class WikiGuardrailsPayload(BaseModel):
    installation_id: int
    repo_id: int
    org_rules: list[WikiRule] = Field(default_factory=list)
    repo_rules: list[WikiRule] = Field(default_factory=list)
    retrieval_skipped_reason: Literal["partial_migration", "error"] | None = None
    token_usage: dict[str, int] = Field(default_factory=lambda: {"embedding_tokens": 0})


Category = Literal["security", "logic", "observability"]
Severity = Literal["critical", "high", "medium", "low"]
SEVERITY_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}


class ModelFinding(BaseModel):
    file: str
    line_start: int
    line_end: int
    side: Literal["RIGHT", "LEFT"]
    category: Category
    severity: Severity
    title: str
    body: str
    cited_rule_ids: list[int] = Field(default_factory=list)
    code_snippet: str


class ReviewOutput(BaseModel):
    summary: str
    findings: list[ModelFinding] = Field(default_factory=list)


def review_output_schema() -> dict:
    """JSON schema for structured outputs (strict: no extra keys, all required)."""
    finding = {
        "type": "object",
        "additionalProperties": False,
        "required": ["file", "line_start", "line_end", "side", "category", "severity",
                     "title", "body", "cited_rule_ids", "code_snippet"],
        "properties": {
            "file": {"type": "string"},
            "line_start": {"type": "integer"},
            "line_end": {"type": "integer"},
            "side": {"type": "string", "enum": ["RIGHT", "LEFT"]},
            "category": {"type": "string", "enum": ["security", "logic", "observability"]},
            "severity": {"type": "string", "enum": ["critical", "high", "medium", "low"]},
            "title": {"type": "string"},
            "body": {"type": "string"},
            "cited_rule_ids": {"type": "array", "items": {"type": "integer"}},
            "code_snippet": {"type": "string"},
        },
    }
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["summary", "findings"],
        "properties": {"summary": {"type": "string"},
                       "findings": {"type": "array", "items": finding}},
    }
