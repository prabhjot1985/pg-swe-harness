"""Effective per-tenant settings (spec.md §9.1).

``installations.settings`` stores validated overrides as nested JSON, for example
``{"spend": {"ceiling_usd": 50}, "security": {"allow_fork_prs": true}}``.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from harness.config import Settings

# Built-in prune patterns (code-agent/spec.md §3.2). Tenants may only extend them.
DEFAULT_PRUNE_PATTERNS: tuple[str, ...] = (
    # Lockfiles
    "**/package-lock.json", "**/yarn.lock", "**/pnpm-lock.yaml", "**/poetry.lock",
    "**/Pipfile.lock", "**/uv.lock", "**/Cargo.lock", "**/go.sum", "**/composer.lock",
    "**/Gemfile.lock", "**/*.lock",
    # Vendored and generated code
    "vendor/**", "**/vendor/**", "**/node_modules/**", "third_party/**", "**/dist/**",
    "**/build/**", "**/*.min.js", "**/*.min.css", "**/*.map", "**/*_pb2.py", "**/*.pb.go",
    "**/*.generated.*", "**/__generated__/**", "**/__snapshots__/**", "**/*.snap",
    # Binaries and images
    "**/*.png", "**/*.jpg", "**/*.jpeg", "**/*.gif", "**/*.ico", "**/*.webp", "**/*.pdf",
    "**/*.zip", "**/*.gz", "**/*.tar", "**/*.jar", "**/*.so", "**/*.dylib", "**/*.dll",
    "**/*.exe", "**/*.woff", "**/*.woff2", "**/*.ttf", "**/*.otf", "**/*.mp4", "**/*.mp3",
    "**/*.svg",
    # Changes that touch only Markdown
    "**/*.md", "**/*.mdx",
)

SEVERITIES = ("low", "medium", "high", "critical")


def _get(overrides: dict[str, Any] | None, dotted: str) -> Any:
    node: Any = overrides or {}
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def _pick(overrides: dict | None, dotted: str, default: Any) -> Any:
    v = _get(overrides, dotted)
    return default if v is None else v


def allow_fork_prs(settings: Settings, overrides: dict | None) -> bool:
    return bool(_pick(overrides, "security.allow_fork_prs", settings.allow_fork_prs))


def include_drafts(settings: Settings, overrides: dict | None) -> bool:
    return bool(_pick(overrides, "review.include_drafts", settings.include_drafts))


def effective_ceiling_usd(settings: Settings, overrides: dict | None) -> Decimal:
    """``min(settings.spend.ceiling_usd or deployment default, deployment max)`` (§8.2)."""
    v = _get(overrides, "spend.ceiling_usd")
    ceiling = settings.spend_default_ceiling_usd if v is None else Decimal(str(v))
    return min(ceiling, settings.spend_max_ceiling_usd)


@dataclass(frozen=True)
class AgentSettings:
    """The effective settings the Code, Wiki and Review agents read for one tenant."""

    review_mode: str  # 'live' | 'shadow'
    review_model: str
    summary_model: str
    prompt_version: str
    token_budget: int
    max_inline_comments: int
    post_when_clean: bool
    block_severity: str
    code_context_k: int
    backfill_max_files: int
    prune_patterns: tuple[str, ...]
    wiki_org_rules_k: int
    wiki_repo_rules_k: int
    wiki_min_confidence: float


def agent_settings(settings: Settings, overrides: dict | None) -> AgentSettings:
    # Token budget and backfill size are capped at the deployment default ("capped").
    budget = min(int(_pick(overrides, "review.token_budget", settings.review_token_budget)),
                 settings.review_token_budget)
    backfill = min(int(_pick(overrides, "code.backfill_max_files",
                             settings.code_backfill_max_files)),
                   settings.code_backfill_max_files)
    extra = tuple(_pick(overrides, "prune.patterns", []) or ())
    return AgentSettings(
        review_mode=str(_pick(overrides, "review.mode", settings.review_mode)),
        review_model=str(_pick(overrides, "review.model", settings.review_model)),
        summary_model=str(_pick(overrides, "summary.model", settings.summary_model)),
        prompt_version=str(_pick(overrides, "review.prompt_version", settings.prompt_version)),
        token_budget=budget,
        max_inline_comments=int(_pick(overrides, "review.max_inline_comments",
                                      settings.review_max_inline_comments)),
        post_when_clean=bool(_pick(overrides, "review.post_when_clean",
                                   settings.review_post_when_clean)),
        block_severity=str(_pick(overrides, "delivery.block_severity", settings.block_severity)),
        code_context_k=int(_pick(overrides, "code.context_k", settings.code_context_k)),
        backfill_max_files=backfill,
        prune_patterns=DEFAULT_PRUNE_PATTERNS + tuple(settings.prune_patterns) + extra,
        wiki_org_rules_k=int(_pick(overrides, "wiki.org_rules_k", settings.wiki_org_rules_k)),
        wiki_repo_rules_k=int(_pick(overrides, "wiki.repo_rules_k", settings.wiki_repo_rules_k)),
        wiki_min_confidence=float(_pick(overrides, "wiki.min_confidence",
                                        settings.wiki_min_confidence)),
    )
