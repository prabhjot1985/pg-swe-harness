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


def _repo_override(overrides: dict | None, repo_full_name: str | None, key: str) -> Any:
    if not repo_full_name or not isinstance(overrides, dict):
        return None
    repos = overrides.get("repos")
    if not isinstance(repos, dict):
        return None
    repo_cfg = repos.get(repo_full_name)
    if not isinstance(repo_cfg, dict):
        return None
    return repo_cfg.get(key)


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


def agent_settings(settings: Settings, overrides: dict | None, *,
                   repo_full_name: str | None = None) -> AgentSettings:
    # Token budget and backfill size are capped at the deployment default ("capped").
    budget = min(int(_pick(overrides, "review.token_budget", settings.review_token_budget)),
                 settings.review_token_budget)
    backfill = min(int(_pick(overrides, "code.backfill_max_files",
                             settings.code_backfill_max_files)),
                   settings.code_backfill_max_files)
    extra = tuple(_pick(overrides, "prune.patterns", []) or ())
    review_mode = _repo_override(overrides, repo_full_name, "review_mode")
    if review_mode is None:
        review_mode = _pick(overrides, "review.mode", settings.review_mode)
    review_model = _repo_override(overrides, repo_full_name, "review_model")
    if review_model is None:
        review_model = _pick(overrides, "review.model", settings.review_model)
    summary_model = _repo_override(overrides, repo_full_name, "summary_model")
    if summary_model is None:
        summary_model = _pick(overrides, "summary.model", settings.summary_model)
    return AgentSettings(
        review_mode=str(review_mode),
        review_model=str(review_model),
        summary_model=str(summary_model),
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


# ---------------------------------------------------------------------------
# Task Orchestrator (task-orchestrator/spec.md §13.1)
# ---------------------------------------------------------------------------

DEFAULT_FORBIDDEN_PATHS: tuple[str, ...] = (
    ".github/workflows/**", ".agentharness/**", "**/*.pem", "**/.env*",
)
DEFAULT_EGRESS_ALLOWLIST: tuple[str, ...] = (
    "github.com", "codeload.github.com", "objects.githubusercontent.com",
    "registry.npmjs.org", "registry.yarnpkg.com",
    "pypi.org", "files.pythonhosted.org",
    "crates.io", "index.crates.io", "static.crates.io",
    "proxy.golang.org", "sum.golang.org",
    "repo.maven.apache.org", "repo1.maven.org",
)
PERMISSION_LEVELS = {"none": 0, "read": 1, "triage": 2, "write": 3, "maintain": 4, "admin": 5}
SANDBOX_SIZES = ("small", "medium", "large")


@dataclass(frozen=True)
class TaskSettings:
    enabled_repos: tuple[str, ...]   # full names, or "*" for every repository
    runner: str
    model: str
    max_turns: int
    trigger_label: str
    project_ready_status: str
    min_trigger_permission: str
    code_context_k: int
    sandbox_size: str
    sandbox_disk_gib: int
    setup_timeout_s: int
    max_wall_clock_s: int
    max_usd_per_run: Decimal
    max_iterations: int
    total_budget_multiplier: int
    iteration_debounce_s: int
    in_run_test_retries: int
    autofix_min_severity: str
    autofix_ci: bool
    forbidden_paths: tuple[str, ...]
    max_changed_files: int
    max_changed_lines: int
    max_patch_bytes: int
    egress_allowlist: tuple[str, ...]
    max_concurrent_sandboxes_per_install: int
    keep_transcripts: bool
    thinking_budget: int | None = None

    def enabled_for(self, full_name: str) -> bool:
        return "*" in self.enabled_repos or full_name in self.enabled_repos

    @property
    def total_budget_usd(self) -> Decimal:
        return self.max_usd_per_run * self.total_budget_multiplier


def task_settings(settings: Settings, overrides: dict | None, *,
                  public_repo: bool = False,
                  repo_full_name: str | None = None) -> TaskSettings:
    """Effective task settings. Capped values never exceed the deployment default."""
    def capped(key: str, default, lo=None, *, repo_key: str | None = None):
        repo_val = _repo_override(overrides, repo_full_name, repo_key) if repo_key else None
        raw = repo_val if repo_val is not None else _pick(overrides, key, default)
        v = type(default)(raw)
        v = min(v, default)
        return max(v, lo) if lo is not None else v

    enabled = _get(overrides, "task.enabled_repos")
    if enabled is None:
        enabled = ["*"] if settings.task_enabled else []
    runner_val = _repo_override(overrides, repo_full_name, "agent_runner")
    if runner_val is None:
        runner_val = _pick(overrides, "agent.runner", settings.agent_runner)
    runner = str(runner_val)
    if runner not in settings.agent_runner_allowlist:
        runner = settings.agent_runner
    model_val = _repo_override(overrides, repo_full_name, "agent_model")
    if model_val is None:
        model_val = _pick(overrides, "agent.model", settings.agent_model)
    model = str(model_val)
    if settings.agent_model_allowlist and model not in settings.agent_model_allowlist:
        model = settings.agent_model
    max_turns = capped("agent.max_turns", settings.agent_max_turns, 1, repo_key="agent_max_turns")
    raw_thinking = _repo_override(overrides, repo_full_name, "thinking_budget")
    if raw_thinking is None:
        raw_thinking = _get(overrides, "agent.thinking_budget")
    thinking_budget = (
        int(raw_thinking) if raw_thinking is not None else settings.agent_thinking_budget
    )
    if thinking_budget is not None:
        thinking_budget = max(0, thinking_budget)
        if settings.agent_thinking_budget is not None:
            thinking_budget = min(thinking_budget, settings.agent_thinking_budget)
    perm = str(_pick(overrides, "task.min_trigger_permission",
                     settings.task_min_trigger_permission))
    if PERMISSION_LEVELS.get(perm, 0) < PERMISSION_LEVELS["write"] and public_repo:
        perm = "write"  # §10.3
    size = str(_pick(overrides, "task.sandbox_size", settings.task_sandbox_size))
    if size not in SANDBOX_SIZES or SANDBOX_SIZES.index(size) > SANDBOX_SIZES.index(
            settings.task_sandbox_size):
        size = settings.task_sandbox_size
    return TaskSettings(
        enabled_repos=tuple(enabled),
        runner=runner,
        model=model,
        max_turns=max_turns,
        trigger_label=str(_pick(overrides, "task.trigger_label", settings.task_trigger_label)),
        project_ready_status=str(_pick(overrides, "task.project_ready_status",
                                       settings.task_project_ready_status)),
        min_trigger_permission=perm,
        code_context_k=int(_pick(overrides, "task.code_context_k",
                                 settings.task_code_context_k)),
        sandbox_size=size,
        sandbox_disk_gib=capped("task.sandbox_disk_gib", settings.task_sandbox_disk_gib),
        setup_timeout_s=capped("task.setup_timeout_s", settings.task_setup_timeout_s, 30),
        max_wall_clock_s=capped("task.max_wall_clock_s", settings.task_max_wall_clock_s, 300),
        max_usd_per_run=capped("task.max_usd_per_run", settings.task_max_usd_per_run,
                               repo_key="max_usd_per_run"),
        max_iterations=int(_pick(overrides, "task.max_iterations",
                                 settings.task_max_iterations)),
        total_budget_multiplier=settings.task_total_budget_multiplier,
        iteration_debounce_s=settings.task_iteration_debounce_s,
        in_run_test_retries=int(_pick(overrides, "task.in_run_test_retries",
                                      settings.task_in_run_test_retries)),
        autofix_min_severity=str(_pick(overrides, "task.autofix_min_severity",
                                       settings.task_autofix_min_severity)),
        autofix_ci=bool(_pick(overrides, "task.autofix_ci", settings.task_autofix_ci)),
        forbidden_paths=DEFAULT_FORBIDDEN_PATHS + tuple(settings.task_forbidden_paths)
        + tuple(_pick(overrides, "task.forbidden_paths", []) or ()),
        max_changed_files=capped("task.max_changed_files", settings.task_max_changed_files, 1),
        max_changed_lines=capped("task.max_changed_lines", settings.task_max_changed_lines, 1),
        max_patch_bytes=settings.task_max_patch_bytes,
        egress_allowlist=DEFAULT_EGRESS_ALLOWLIST + tuple(settings.task_egress_allowlist)
        + tuple(_pick(overrides, "task.egress_allowlist", []) or ()),
        max_concurrent_sandboxes_per_install=capped(
            "task.max_concurrent_sandboxes_per_install",
            settings.task_max_concurrent_sandboxes_per_install, 1),
        keep_transcripts=bool(_pick(overrides, "task.keep_transcripts",
                                    settings.task_keep_transcripts)),
        thinking_budget=thinking_budget,
    )
