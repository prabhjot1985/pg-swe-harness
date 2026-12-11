"""Effective per-tenant settings (spec.md §9.1).

``installations.settings`` stores validated overrides as nested JSON, for example
``{"spend": {"ceiling_usd": 50}, "security": {"allow_fork_prs": true}}``.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from harness.config import Settings


def _get(overrides: dict[str, Any] | None, dotted: str) -> Any:
    node: Any = overrides or {}
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def allow_fork_prs(settings: Settings, overrides: dict | None) -> bool:
    v = _get(overrides, "security.allow_fork_prs")
    return settings.allow_fork_prs if v is None else bool(v)


def include_drafts(settings: Settings, overrides: dict | None) -> bool:
    v = _get(overrides, "review.include_drafts")
    return settings.include_drafts if v is None else bool(v)


def effective_ceiling_usd(settings: Settings, overrides: dict | None) -> Decimal:
    """``min(settings.spend.ceiling_usd or deployment default, deployment max)`` (§8.2)."""
    v = _get(overrides, "spend.ceiling_usd")
    ceiling = settings.spend_default_ceiling_usd if v is None else Decimal(str(v))
    return min(ceiling, settings.spend_max_ceiling_usd)
