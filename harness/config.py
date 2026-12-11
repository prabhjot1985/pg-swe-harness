"""Deployment configuration (spec.md §9).

Global defaults come from environment variables prefixed with ``HARNESS_``.
Per-tenant overrides live in ``installations.settings`` and are resolved by
:mod:`harness.tenant_settings`.
"""

from __future__ import annotations

import socket
import uuid
from decimal import Decimal
from functools import lru_cache

from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class ModelPrice(BaseModel):
    """USD per million tokens (spec.md §8.1)."""

    input: Decimal = Decimal("0")
    cached_input: Decimal = Decimal("0")
    output: Decimal = Decimal("0")
    embedding: Decimal = Decimal("0")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="HARNESS_", env_nested_delimiter="__")

    database_url: str = "postgresql://harness:harness@localhost:5432/harness"

    # Webhooks (spec.md §4.1). The previous secret is accepted during rotation.
    webhook_secret: SecretStr = SecretStr("")
    webhook_secret_previous: SecretStr | None = None

    # GitHub App credentials (spec.md §7). The key is read from a file so it never
    # sits in the environment of child processes.
    github_app_id: str | None = None
    github_private_key_path: str | None = None
    github_app_slug: str | None = None  # bot login is '<slug>[bot]'; its events are ignored

    # Review publication: 'shadow' (CaptureSink only) until a tenant is promoted to
    # 'live' (GitHubSink), per the M1 rollout. Overridable with review.mode.
    review_mode: str = "shadow"

    # Operator API bearer token (spec.md §10).
    admin_token: SecretStr = SecretStr("")

    # Embeddings (spec.md §9.1, cluster-wide). Served by an OpenAI-compatible
    # /v1/embeddings endpoint; the key is read from a file like the App key.
    embedding_model: str = "text-embedding-3-small"
    embedding_dimension: int = 1536
    embedding_api_url: str = "https://api.openai.com/v1"
    embedding_api_key_path: str | None = None

    # Models (spec.md §9.1). The Anthropic SDK resolves its own credentials
    # (ANTHROPIC_API_KEY or a workload identity); nothing is stored here.
    review_model: str = "claude-opus-5-5"
    summary_model: str = "claude-haiku-5-5"  # small, low-cost model for summaries/extraction
    review_effort: str = "high"
    summary_effort: str = "low"
    prompt_version: str = "review-v1"

    # Review Agent (spec.md §9.1).
    review_token_budget: int = 60_000
    review_max_inline_comments: int = 10
    review_post_when_clean: bool = False
    review_output_max_tokens: int = 16_000
    block_severity: str = "high"  # harness/review check run (delivery spec §15)
    publish_check_run: bool = True

    # Code Agent (spec.md §9.1, code-agent/spec.md).
    code_context_k: int = 3
    code_ast_threshold_tokens: int = 8_000
    code_backfill_max_files: int = 5_000
    code_backfill_chunk: int = 50
    code_max_summary_input_chars: int = 48_000
    code_workspace_quota_bytes: int = 2 * 1024**3
    code_agent_timeout_s: float = 60.0
    prune_patterns: list[str] = Field(default_factory=list)  # extends the built-in defaults

    # Wiki Agent (spec.md §9.1, wiki-agent/spec.md).
    wiki_org_rules_k: int = 5
    wiki_repo_rules_k: int = 5
    wiki_min_confidence: float = 0.50
    wiki_max_context_tokens: int = 4_000
    wiki_agent_timeout_s: float = 10.0

    # Feedback (review-agent/spec.md §5).
    feedback_poll_window_days: int = 14
    reactions_poll_interval_s: int = 900
    wiki_feedback_interval_s: int = 3600

    # Tenant defaults (spec.md §9.1).
    allow_fork_prs: bool = False
    include_drafts: bool = True

    # Spend (spec.md §8.2). Defaults cover the default models; deployments
    # override them with HARNESS_PRICING (JSON) and must keep them current.
    spend_default_ceiling_usd: Decimal = Decimal("100")
    spend_max_ceiling_usd: Decimal = Decimal("1000")
    pricing: dict[str, ModelPrice] = Field(default_factory=lambda: {
        "claude-opus-5-5": ModelPrice(input=Decimal("4"), cached_input=Decimal("0.20"),
                                      output=Decimal("20")),
        "claude-haiku-5-5": ModelPrice(input=Decimal("0.10"), cached_input=Decimal("0.01"),
                                       output=Decimal("0.50")),
        "text-embedding-3-small": ModelPrice(embedding=Decimal("0.02")),
    })

    # Evals (spec.md §11).
    eval_f1_tolerance: float = 0.02
    eval_max_fp_rate: float = 0.25

    # Queue (spec.md §5).
    max_concurrent_per_install: int = 3
    lease_timeout_s: int = 300
    heartbeat_s: int = 30
    poll_interval_s: float = 1.0
    worker_concurrency: int = 4
    worker_id: str = Field(
        default_factory=lambda: f"{socket.gethostname()}-{uuid.uuid4().hex[:8]}"
    )

    # Retention (spec.md §5.4).
    done_retention_days: int = 7
    dead_retention_days: int = 30
    delivery_retention_days: int = 7

    # Per-pool statement timeout for workers (spec.md §7).
    worker_statement_timeout_ms: int = 15_000


@lru_cache
def get_settings() -> Settings:
    return Settings()
