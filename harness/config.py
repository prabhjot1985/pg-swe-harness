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
from typing import Any, Literal

from pydantic import BaseModel, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ModelPrice(BaseModel):
    """USD per million tokens (spec.md §8.1)."""

    input: Decimal = Decimal("0")
    cached_input: Decimal = Decimal("0")
    output: Decimal = Decimal("0")
    embedding: Decimal = Decimal("0")


def default_pricing() -> dict[str, ModelPrice]:
    """Published per-1M-token USD pricing for built-in models (spec.md §8.1)."""
    return {
        "claude-opus-5-5": ModelPrice(input=Decimal("4"), cached_input=Decimal("0.20"),
                                      output=Decimal("20")),
        "claude-sonnet-5-5": ModelPrice(input=Decimal("2"), cached_input=Decimal("0.10"),
                                        output=Decimal("10")),
        "claude-haiku-5-5": ModelPrice(input=Decimal("0.10"), cached_input=Decimal("0.01"),
                                       output=Decimal("0.50")),
        "text-embedding-3-small": ModelPrice(embedding=Decimal("0.02")),
        "gemini-2.5-pro": ModelPrice(input=Decimal("1.25"), cached_input=Decimal("0.125"),
                                     output=Decimal("10.00")),
        "gemini-2.5-flash": ModelPrice(input=Decimal("0.30"), cached_input=Decimal("0.03"),
                                       output=Decimal("2.50")),
        "gemini-3.5-flash-lite": ModelPrice(input=Decimal("0.30"), cached_input=Decimal("0.03"),
                                            output=Decimal("2.50")),
        "gemini-3.8-flash": ModelPrice(input=Decimal("0.75"), cached_input=Decimal("0.075"),
                                       output=Decimal("3.75")),
        "gemini-4-neon": ModelPrice(input=Decimal("3.00"), cached_input=Decimal("0.15"),
                                    output=Decimal("15.00")),
        "gemini-4-hydrogen": ModelPrice(input=Decimal("1.50"), cached_input=Decimal("0.075"),
                                        output=Decimal("7.50")),
        "gemini-embedding-001": ModelPrice(embedding=Decimal("0.15")),
        "gpt-5.3-codex": ModelPrice(input=Decimal("1.75"), cached_input=Decimal("0.175"),
                                    output=Decimal("14.00")),
        "gpt-5.2-codex": ModelPrice(input=Decimal("1.75"), cached_input=Decimal("0.175"),
                                    output=Decimal("14.00")),
        "gpt-5.1-codex": ModelPrice(input=Decimal("1.25"), cached_input=Decimal("0.125"),
                                    output=Decimal("10.00")),
        "gpt-5.1-codex-max": ModelPrice(input=Decimal("1.25"), cached_input=Decimal("0.125"),
                                        output=Decimal("10.00")),
        "gpt-5.1-codex-mini": ModelPrice(input=Decimal("0.25"), cached_input=Decimal("0.025"),
                                         output=Decimal("2.00")),
        "gpt-5-codex": ModelPrice(input=Decimal("1.25"), cached_input=Decimal("0.125"),
                                  output=Decimal("10.00")),
        "codex-mini-latest": ModelPrice(input=Decimal("1.50"), cached_input=Decimal("0.375"),
                                        output=Decimal("6.00")),
    }


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="HARNESS_", env_nested_delimiter="__", env_ignore_empty=True
    )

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

    # M3 Tenant Portal & OAuth/BYOK settings.
    portal_url: str = "http://localhost:3000"
    github_oauth_client_id: str | None = None
    github_oauth_client_secret: SecretStr = SecretStr("")
    github_oauth_base_url: str = "https://github.com"
    github_api_base_url: str = "https://api.github.com"
    session_secret: SecretStr = SecretStr("")
    session_ttl_hours: int = 168
    secrets_key: SecretStr = SecretStr("")

    # Provider preset: 'anthropic', 'gemini', or 'openai'. Setting HARNESS_LLM_PROVIDER=gemini
    # or openai switches unset model/runner/embedding defaults; explicit overrides still win.
    llm_provider: Literal["anthropic", "gemini", "openai"] = "anthropic"
    embedding_provider: Literal["auto", "openai", "gemini"] = "auto"

    # Embeddings (spec.md §9.1, cluster-wide). Served by an OpenAI-compatible
    # /v1/embeddings endpoint or Gemini's batchEmbedContents endpoint.
    embedding_model: str = "text-embedding-3-small"
    embedding_dimension: int = 1536
    embedding_api_url: str = "https://api.openai.com/v1"
    embedding_api_key_path: str | None = None

    # Gemini API credentials (read from file or GEMINI_API_KEY env var).
    gemini_api_url: str = "https://generativelanguage.googleapis.com"
    gemini_api_key_path: str | None = None

    # OpenAI API credentials (read from file or OPENAI_API_KEY env var).
    openai_api_url: str = "https://api.openai.com/v1"
    openai_api_key_path: str | None = None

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
    review_output_max_tokens: int = 32_768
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
    pricing: dict[str, ModelPrice] = Field(default_factory=default_pricing)

    # Evals (spec.md §11).
    eval_f1_tolerance: float = 0.02
    eval_max_fp_rate: float = 0.25

    # Shadow week before go-live (BUILD_PLAN M1): /admin/reviews/shadow/report calls a
    # tenant ready when its labelled shadow findings meet all three.
    shadow_min_days: int = 7
    shadow_min_labeled: int = 30
    shadow_precision_target: float = 0.75  # valid / labelled; nits count against it

    # Task Orchestrator (task-orchestrator/spec.md §13.1). Caps are the deployment
    # defaults: tenant overrides may lower them, not raise them.
    agent_runner: str = "claude-code"
    agent_runner_allowlist: list[str] = Field(
        default_factory=lambda: ["claude-code", "codex", "gemini"]
    )
    agent_model: str = "claude-sonnet-5-5"
    agent_model_allowlist: list[str] = Field(default_factory=list)  # empty: any priced model
    agent_max_turns: int = 200
    agent_thinking_budget: int | None = None
    task_enabled: bool = False
    task_trigger_label: str = "agent:ready"
    task_project_ready_status: str = "Agent Ready"
    task_min_trigger_permission: str = "write"
    task_code_context_k: int = 8
    task_sandbox_size: str = "medium"
    task_sandbox_disk_gib: int = 30
    task_setup_timeout_s: int = 600
    task_max_wall_clock_s: int = 2700
    task_max_usd_per_run: Decimal = Decimal("5.00")
    task_max_iterations: int = 3
    task_total_budget_multiplier: int = 3
    task_iteration_debounce_s: int = 120
    task_in_run_test_retries: int = 1
    task_autofix_min_severity: str = "high"
    task_autofix_ci: bool = True
    task_forbidden_paths: list[str] = Field(default_factory=list)  # extends the defaults
    task_max_changed_files: int = 50
    task_max_changed_lines: int = 2000
    task_max_patch_bytes: int = 10 * 1024 * 1024
    task_egress_allowlist: list[str] = Field(default_factory=list)  # extends the defaults
    task_max_concurrent_sandboxes_per_install: int = 2
    task_max_concurrent_sandboxes: int = 10
    task_keep_transcripts: bool = False
    task_heartbeat_timeout_s: int = 300
    task_max_infra_attempts: int = 3

    # Sandboxes (task-orchestrator/spec.md §5). The callback and gateway URLs are as
    # seen from inside the sandbox network.
    sandbox_provider: str = "docker"  # 'docker' | 'fargate'
    sandbox_image: str = "pg-swe-harness/sandbox:dev"
    sandbox_callback_url: str = "http://api:8080"
    sandbox_gateway_url: str = "http://gateway:8090"
    sandbox_proxy_url: str | None = "http://egress-proxy:3128"
    sandbox_docker_network: str = "harness-sandbox"
    sandbox_fargate_cluster: str | None = None
    sandbox_fargate_task_definition: str | None = None
    sandbox_fargate_subnets: list[str] = Field(default_factory=list)
    sandbox_fargate_security_groups: list[str] = Field(default_factory=list)
    sandbox_fargate_container: str = "sandbox"

    # LLM gateway (task-orchestrator/spec.md §5.4). Provider keys live only here.
    gateway_anthropic_url: str = "https://api.anthropic.com"
    gateway_anthropic_key_path: str | None = None  # default: ANTHROPIC_API_KEY
    gateway_openai_url: str = "https://api.openai.com/v1"
    gateway_openai_key_path: str | None = None     # default: OPENAI_API_KEY
    gateway_gemini_url: str = "https://generativelanguage.googleapis.com"
    gateway_gemini_key_path: str | None = None     # default: GEMINI_API_KEY
    gateway_timeout_s: float = 600.0

    # Task evals (task-orchestrator/spec.md §12.4).
    eval_task_resolve_tolerance: float = 0.03
    eval_task_max_cost_increase: float = 0.20
    # where resolve/no-op runs put their bind-mounted temp dirs (colima shares only $HOME)
    eval_task_workdir: str | None = None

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

    @model_validator(mode="before")
    @classmethod
    def _drop_blank_overrides(cls, data: Any) -> Any:
        if isinstance(data, dict):
            for key in ("review_model", "summary_model", "agent_runner", "agent_model",
                        "embedding_model", "github_oauth_client_id", "agent_thinking_budget"):
                if data.get(key) == "":
                    data = dict(data)
                    data.pop(key, None)
        return data

    @model_validator(mode="after")
    def _apply_provider_defaults(self) -> Settings:
        if "pricing" in self.model_fields_set:
            # Partial HARNESS_PRICING overrides calibrate listed models without dropping defaults.
            self.pricing = {**default_pricing(), **self.pricing}
        if self.llm_provider == "gemini":
            defaults = {
                "review_model": "gemini-4-neon",
                "summary_model": "gemini-3.5-flash-lite",
                "agent_runner": "gemini",
                "agent_model": "gemini-4-hydrogen",
                "embedding_model": "gemini-embedding-001",
            }
            for field_name, value in defaults.items():
                if field_name not in self.model_fields_set:
                    setattr(self, field_name, value)
        elif self.llm_provider == "openai":
            defaults = {
                "review_model": "gpt-5.3-codex",
                "summary_model": "gpt-5.1-codex-mini",
                "agent_runner": "codex",
                "agent_model": "gpt-5.1-codex-mini",
                "embedding_model": "text-embedding-3-small",
            }
            for field_name, value in defaults.items():
                if field_name not in self.model_fields_set:
                    setattr(self, field_name, value)
        return self

    @property
    def effective_embedding_provider(self) -> Literal["openai", "gemini"]:
        if self.embedding_provider == "gemini":
            return "gemini"
        if self.embedding_provider == "openai":
            return "openai"
        if self.llm_provider == "gemini" or self.embedding_model.startswith("gemini-"):
            return "gemini"
        return "openai"


@lru_cache
def get_settings() -> Settings:
    return Settings()
