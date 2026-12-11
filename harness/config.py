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

    # Operator API bearer token (spec.md §10).
    admin_token: SecretStr = SecretStr("")

    # Embeddings (spec.md §9.1, cluster-wide).
    embedding_model: str = "text-embedding-3-small"
    embedding_dimension: int = 1536

    # Tenant defaults (spec.md §9.1).
    allow_fork_prs: bool = False
    include_drafts: bool = True

    # Spend (spec.md §8.2).
    spend_default_ceiling_usd: Decimal = Decimal("100")
    spend_max_ceiling_usd: Decimal = Decimal("1000")
    pricing: dict[str, ModelPrice] = Field(default_factory=dict)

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
