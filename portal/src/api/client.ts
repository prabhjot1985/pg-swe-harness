export {
  fmtUsd,
  fmtNum,
  fmtCompact,
  fmtPct,
  fmtRelative,
  fmtAbsolute,
  fmtDate,
  fmtDuration,
  durationBetween,
  pctChange,
  pluralize,
  toNumber,
} from "../lib/format";

export type Role = "viewer" | "labeller" | "admin";

export const ROLE_RANK: Record<Role, number> = {
  viewer: 1,
  labeller: 2,
  admin: 3,
};

export interface PortalUser {
  login: string;
  auth_kind: "github" | "operator";
  is_operator: boolean;
  avatar_url: string | null;
  installation_ids: number[];
  session_expires_at?: string | null;
}

export interface InstallationSummary {
  id: number;
  account_login: string;
  account_type: string;
  status: string;
  role?: Role;
  last_webhook_at: string | null;
  review_mode?: string;
  spend_usd?: string | number;
  ceiling_usd?: string | number;
  repositories_count?: number;
  active_sandboxes?: number;
  dead_jobs?: number;
}

export interface AuthMe {
  authenticated: boolean;
  oauth_enabled: boolean;
  operator_login_enabled: boolean;
  github_app_slug: string | null;
  install_url: string | null;
  user: PortalUser | null;
  installations: InstallationSummary[];
}

export interface PortalConfig {
  oauth_enabled: boolean;
  operator_login_enabled: boolean;
  github_app_slug: string | null;
  install_url: string | null;
  available_models: string[];
  available_runners: string[];
  defaults: {
    review_mode: string;
    review_model: string;
    summary_model: string;
    agent_runner: string;
    agent_model: string;
    agent_max_turns: number;
    agent_thinking_budget: number | null;
    task_max_usd_per_run: string | number;
    task_max_iterations: number;
    spend_default_ceiling_usd: string | number;
    spend_max_ceiling_usd: string | number;
  };
}

export interface TokenBreakdown {
  input: number;
  cached_input: number;
  uncached_input: number;
  output: number;
  visible_output: number;
  thinking: number;
  calls: number;
  cache_hit_rate: number | null;
}

export interface RepoOverride {
  review_mode?: "live" | "shadow" | null;
  review_model?: string | null;
  summary_model?: string | null;
  agent_runner?: string | null;
  agent_model?: string | null;
  agent_max_turns?: number | null;
  thinking_budget?: number | null;
  max_usd_per_run?: number | string | null;
}

export interface RepositoryInfo {
  id: number;
  full_name: string;
  default_branch: string;
  is_active: boolean;
  embedding_status: "pending" | "backfilling" | "ready";
  embedding_model: string;
  indexed_files: number;
  task_enabled: boolean;
  overrides: RepoOverride;
  updated_at: string;
}

export interface DeadJob {
  id: number;
  kind: string;
  priority: number;
  serial_key: string | null;
  attempts: number;
  max_attempts: number;
  last_error: string | null;
  finished_at: string | null;
  created_at: string;
}

export interface DailySpendPoint {
  date: string;
  spend_usd: string | number;
}

export interface PreviousPeriodSummary {
  reviews_count: number;
  tasks_count: number;
  spend_usd: string | number;
}

export type OverviewWindow = "24h" | "7d" | "30d" | "all";

export interface EffectiveSettings {
  review_mode: string;
  review_model: string;
  summary_model: string;
  prompt_version: string;
  agent_runner: string;
  agent_model: string;
  agent_max_turns: number;
  agent_thinking_budget: number | null;
  task_enabled_repos: string[];
  task_max_usd_per_run: string | number;
  task_max_iterations: number;
  task_autofix_min_severity: string;
  task_autofix_ci: boolean;
  spend_ceiling_usd: string | number;
}

export interface InstallationOverview {
  window: OverviewWindow;
  installation: {
    id: number;
    account_login: string;
    account_type: string;
    status: string;
    rate_limit_reset_at: string | null;
    last_webhook_at: string | null;
  };
  attention: {
    failed_reviews: number;
    failed_tasks: number;
    active_sandboxes: number;
    dead_jobs: number;
  };
  settings: Record<string, unknown>;
  effective: EffectiveSettings;
  spend: {
    month: string;
    spend_usd: string | number;
    ceiling_usd: string | number;
    over_ceiling: boolean;
    input_tokens: number;
    cached_input_tokens: number;
    uncached_input_tokens: number;
    output_tokens: number;
    embedding_tokens: number;
    cache_hit_rate: number | null;
  };
  reviews: {
    total_reviews: number;
    reviewed_prs: number;
    shadow_reviews: number;
    live_reviews: number;
    total_cost_usd: string | number;
    avg_cost_per_review_usd: string | number;
  };
  tasks: {
    total_tasks: number;
    active_tasks: number;
    merged_tasks: number;
    total_cost_usd: string | number;
    avg_cost_per_task_usd: string | number;
    runs: {
      total: number;
      active_sandboxes: number;
      succeeded: number;
      failed: number;
      input_tokens: number;
      cached_input_tokens: number;
      uncached_input_tokens: number;
      output_tokens: number;
      visible_output_tokens: number;
      thinking_tokens: number;
      calls: number;
      cache_hit_rate: number | null;
    };
  };
  repositories: RepositoryInfo[];
  queue: Record<"pending" | "running" | "done" | "dead", number>;
  dead_jobs: DeadJob[];
  daily_spend?: DailySpendPoint[];
  previous_period?: PreviousPeriodSummary | null;
}

export interface TaskRow {
  id: number;
  repo: string;
  source: string;
  source_key: string;
  source_url: string;
  requested_by: string;
  title: string;
  status: string;
  branch: string | null;
  pr_number: number | null;
  iterations: number;
  spend_usd: string | number;
  last_error: string | null;
  created_at: string;
  updated_at: string;
  latest_run_id: number | null;
  latest_run_status: string | null;
  latest_phase: string | null;
  latest_runner: string | null;
  latest_model: string | null;
  latest_heartbeat_at: string | null;
  latest_cost_usd: string | number | null;
}

export interface TaskRun {
  id: number;
  iteration: number;
  attempt: number;
  trigger: string;
  runner: string;
  runner_version: string;
  model: string;
  sandbox_provider: string;
  sandbox_ref: string | null;
  base_sha: string;
  start_sha: string;
  status: string;
  current_phase: string | null;
  failure_reason: string | null;
  deadline_at: string;
  last_heartbeat_at: string | null;
  result: Record<string, unknown> | null;
  verification: Record<string, unknown> | null;
  token_usage: Record<string, number>;
  token_breakdown: TokenBreakdown;
  thinking_tokens: number;
  cost_usd: string | number;
  budget_usd: string | number;
  log_excerpt: string | null;
  last_log_tail: string | null;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
  patch_bytes: number | null;
}

export interface TaskRunEvent {
  id: number;
  run_id: number;
  kind: string;
  phase: string | null;
  message: string;
  meta: Record<string, unknown>;
  created_at: string;
}

export interface TaskDetail {
  task: TaskRow & {
    installation_id: number;
    repo_id: number;
    source_number: number | null;
    pull_request_id: number | null;
    extra_iterations: number;
  };
  runs: TaskRun[];
  events: TaskRunEvent[];
}

export interface ProviderSecret {
  provider: "anthropic" | "gemini" | "openai";
  configured: boolean;
  hint: string | null;
  updated_by: string | null;
  updated_at: string | null;
}

export interface ShadowFinding {
  finding_id: string;
  file: string;
  line_start: number;
  line_end: number;
  side: string;
  category: string;
  severity: string;
  title: string;
  body?: string;
  cited_rule_ids: number[];
  label: {
    verdict: "valid" | "invalid" | "nit";
    note: string | null;
    labeled_by: string;
    labeled_at: string;
  } | null;
}

export interface PullRequestReviewRow {
  pull_request_id: number;
  repo_id: number;
  repo: string;
  pr_number: number;
  title: string;
  base_ref: string;
  status: string;
  head_sha: string;
  last_reviewed_sha: string | null;
  is_fork: boolean;
  is_draft: boolean;
  is_agent_authored: boolean;
  error: string | null;
  updated_at: string;
  created_at: string;
  review_id: number | null;
  is_shadow: boolean | null;
  model: string | null;
  prompt_version: string | null;
  cost_usd: string | number | null;
  findings: ShadowFinding[] | null;
  reviewed_at: string | null;
  job_id: number | null;
  job_status: string | null;
  job_attempts: number | null;
  job_max_attempts: number | null;
  job_last_error: string | null;
}

export interface ShadowReview {
  review_id: number;
  head_sha: string;
  prompt_version: string;
  model: string;
  cost_usd: string | number;
  created_at: string;
  pr_number: number;
  title: string;
  repo: string;
  findings: ShadowFinding[];
}

export interface ShadowReport {
  installation_id: number;
  review_mode: string;
  targets: {
    min_days: number;
    min_labeled: number;
    precision: number;
  };
  ready: boolean;
  configs: Array<{
    prompt_version: string;
    model: string;
    current: boolean;
    reviews: number;
    pull_requests: number;
    days: number;
    cost_usd: string | number;
    cost_per_review_usd: string | number;
    findings: number;
    findings_per_review: number | null;
    labeled: number;
    label_coverage: number | null;
    valid: number;
    invalid: number;
    nit: number;
    precision: number | null;
    by_category: Record<string, { valid: number; invalid: number; nit: number; precision: number | null }>;
    ready: boolean;
    blockers: string[];
  }>;
}

export interface WikiRule {
  id: number;
  repo_id: number | null;
  repo_full_name: string | null;
  source_type: string;
  source_pr_number: number | null;
  topic_category: string;
  rule_description: string;
  status: string;
  status_reason: string | null;
  superseded_by: number | null;
  reinforcement_count: number;
  confidence: string | number;
  embedding_model: string;
  last_reinforced_at: string;
  created_at: string;
  injected: boolean;
}

export interface WikiCandidates {
  conflicts: Array<{
    id: number;
    repo_id: number | null;
    repo_full_name: string | null;
    org_rule_id: number;
    org_rule_description: string | null;
    topic_category: string;
    rule_description: string;
    source_pr_number: number | null;
    created_at: string;
  }>;
  promotions: Array<{
    topic_category: string;
    rule_description: string;
    rule_ids: number[];
    repos: number[];
  }>;
}

export interface AuditEvent {
  id: number;
  installation_id: number;
  actor: string;
  action: string;
  method: string;
  path: string;
  request_id: string | null;
  meta: Record<string, unknown>;
  created_at: string;
}

export interface InstallationMember {
  installation_id: number;
  github_login: string;
  role: Role;
  added_by: string;
  created_at: string;
  updated_at: string;
}

export class ApiError extends Error {
  status: number;
  requestId: string | null;
  constructor(status: number, message: string, requestId: string | null = null) {
    super(message);
    this.status = status;
    this.requestId = requestId;
  }
}

type UnauthorizedHandler = () => void;
let unauthorizedHandler: UnauthorizedHandler | null = null;

export function onUnauthorized(handler: UnauthorizedHandler): () => void {
  unauthorizedHandler = handler;
  return () => {
    if (unauthorizedHandler === handler) {
      unauthorizedHandler = null;
    }
  };
}

interface ValidationDetailItem {
  msg?: string;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(path, {
    credentials: "include",
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers ?? {}),
    },
    ...init,
  });
  if (!resp.ok) {
    const requestId = resp.headers.get("X-Request-Id");
    let msg = `${resp.status} ${resp.statusText}`;
    try {
      const body = (await resp.json()) as {
        detail?: string | ValidationDetailItem[];
        error?: string;
      };
      if (typeof body?.detail === "string") msg = body.detail;
      else if (Array.isArray(body?.detail)) {
        msg = body.detail.map((d) => d.msg ?? "invalid").join("; ");
      } else if (typeof body?.error === "string") msg = body.error;
    } catch {
      // ignore json parse errors
    }
    if (resp.status === 401 && !path.startsWith("/auth/")) {
      unauthorizedHandler?.();
    }
    throw new ApiError(resp.status, msg, requestId);
  }
  return (await resp.json()) as T;
}

export const api = {
  me: () => request<AuthMe>("/auth/me"),
  config: () => request<PortalConfig>("/api/portal/config"),
  loginOperator: (token: string) =>
    request<{ authenticated: boolean; user: PortalUser }>("/auth/operator", {
      method: "POST",
      body: JSON.stringify({ token }),
    }),
  logout: () => request<{ ok: boolean }>("/auth/logout", { method: "POST" }),
  logoutAll: () => request<{ ok: boolean }>("/auth/logout-all", { method: "POST" }),
  refreshInstallations: () =>
    request<{ installation_ids: number[]; installations: InstallationSummary[] }>(
      "/auth/refresh-installations",
      { method: "POST" }
    ),
  listInstallations: () =>
    request<{ installations: InstallationSummary[] }>("/api/portal/installations"),
  overview: (iid: number, window: OverviewWindow = "30d") =>
    request<InstallationOverview>(
      `/api/portal/installations/${iid}/overview?window=${encodeURIComponent(window)}`
    ),
  patchSettings: (iid: number, patch: Record<string, unknown>) =>
    request<{
      installation_id: number;
      settings: Record<string, unknown>;
      effective: EffectiveSettings;
    }>(`/api/portal/installations/${iid}/settings`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    }),
  listSecrets: (iid: number) =>
    request<{ secrets: ProviderSecret[] }>(`/api/portal/installations/${iid}/secrets`),
  putSecret: (iid: number, provider: string, api_key: string) =>
    request<ProviderSecret>(`/api/portal/installations/${iid}/secrets/${provider}`, {
      method: "PUT",
      body: JSON.stringify({ api_key }),
    }),
  deleteSecret: (iid: number, provider: string) =>
    request<{ provider: string; deleted: boolean }>(
      `/api/portal/installations/${iid}/secrets/${provider}`,
      { method: "DELETE" }
    ),
  reindexRepo: (iid: number, repoId: number) =>
    request<{ job_id: number; repo_id: number; embedding_status: string }>(
      `/api/portal/installations/${iid}/repositories/${repoId}/reindex`,
      { method: "POST" }
    ),
  reindexPending: (iid: number) =>
    request<{ queued: number }>(
      `/api/portal/installations/${iid}/repositories/reindex-pending`,
      { method: "POST" }
    ),
  retryJob: (iid: number, jobId: number) =>
    request<{ id: number; status: string }>(
      `/api/portal/installations/${iid}/jobs/${jobId}/retry`,
      { method: "POST" }
    ),
  retryDeadJobs: (iid: number, kind?: string) =>
    request<{ retried: number }>(`/api/portal/installations/${iid}/jobs/retry-dead`, {
      method: "POST",
      body: JSON.stringify(kind ? { kind } : {}),
    }),
  listTasks: (
    iid: number,
    params?: { status?: string; repo?: string; q?: string; offset?: number; limit?: number }
  ) => {
    const qs = new URLSearchParams();
    if (params?.status) qs.set("status", params.status);
    if (params?.repo) qs.set("repo", params.repo);
    if (params?.q) qs.set("q", params.q);
    if (params?.offset != null) qs.set("offset", String(params.offset));
    if (params?.limit != null) qs.set("limit", String(params.limit));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return request<{
      tasks: TaskRow[];
      total: number;
      limit: number;
      offset: number;
      has_more: boolean;
      runs: { sandboxes: number; succeeded: number; failed: number; cost_usd: string | number };
    }>(`/api/portal/installations/${iid}/tasks${suffix}`);
  },
  getTask: (iid: number, taskId: number) =>
    request<TaskDetail>(`/api/portal/installations/${iid}/tasks/${taskId}`),
  cancelTask: (iid: number, taskId: number) =>
    request<{ task_id: number; outcome: string }>(
      `/api/portal/installations/${iid}/tasks/${taskId}/cancel`,
      { method: "POST" }
    ),
  retryTask: (iid: number, taskId: number) =>
    request<{ task_id: number; status: string }>(
      `/api/portal/installations/${iid}/tasks/${taskId}/retry`,
      { method: "POST" }
    ),
  listReviews: (
    iid: number,
    params?: { status?: string; repo?: string; q?: string; offset?: number; limit?: number }
  ) => {
    const qs = new URLSearchParams();
    if (params?.status) qs.set("status", params.status);
    if (params?.repo) qs.set("repo", params.repo);
    if (params?.q) qs.set("q", params.q);
    if (params?.offset != null) qs.set("offset", String(params.offset));
    if (params?.limit != null) qs.set("limit", String(params.limit));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return request<{
      reviews: PullRequestReviewRow[];
      total: number;
      limit: number;
      offset: number;
      has_more: boolean;
    }>(`/api/portal/installations/${iid}/reviews${suffix}`);
  },
  rerunReview: (iid: number, repo_id: number, pr_number: number) =>
    request<{ job_id: number; head_sha: string }>(
      `/api/portal/installations/${iid}/reviews/rerun`,
      { method: "POST", body: JSON.stringify({ repo_id, pr_number }) }
    ),
  listShadowReviews: (iid: number, unlabeled: boolean) =>
    request<{ reviews: ShadowReview[] }>(
      `/api/portal/installations/${iid}/reviews/shadow?unlabeled=${unlabeled ? "true" : "false"}`
    ),
  labelFinding: (
    iid: number,
    reviewId: number,
    findingId: string,
    body: { verdict: "valid" | "invalid" | "nit"; note?: string }
  ) =>
    request<{ review_id: number; finding_id: string; verdict: string }>(
      `/api/portal/installations/${iid}/reviews/${reviewId}/findings/${encodeURIComponent(findingId)}/label`,
      { method: "PUT", body: JSON.stringify(body) }
    ),
  shadowReport: (iid: number) =>
    request<ShadowReport>(`/api/portal/installations/${iid}/reviews/shadow/report`),
  promoteLive: (iid: number) =>
    request<{
      installation_id: number;
      settings: Record<string, unknown>;
      effective: EffectiveSettings;
    }>(`/api/portal/installations/${iid}/reviews/promote-live`, { method: "POST" }),
  listWikiRules: (
    iid: number,
    params: {
      status?: string;
      repo_id?: number | null;
      flagged?: boolean;
      q?: string;
      offset?: number;
      limit?: number;
    }
  ) => {
    const qs = new URLSearchParams();
    if (params.status && params.status !== "all") qs.set("status", params.status);
    if (params.repo_id != null) qs.set("repo_id", String(params.repo_id));
    if (params.flagged) qs.set("flagged", "true");
    if (params.q) qs.set("q", params.q);
    if (params.offset != null) qs.set("offset", String(params.offset));
    if (params.limit != null) qs.set("limit", String(params.limit));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return request<{
      rules: WikiRule[];
      total: number;
      limit: number;
      offset: number;
      has_more: boolean;
    }>(`/api/portal/installations/${iid}/wiki/rules${suffix}`);
  },
  seedWikiRule: (
    iid: number,
    body: { repo_id: number | null; topic_category: string; rule_description: string }
  ) =>
    request<{ rule_id: number }>(`/api/portal/installations/${iid}/wiki/rules`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  patchWikiRule: (iid: number, ruleId: number, action: "deprecate" | "promote") =>
    request<{ rule_id: number; action: string }>(
      `/api/portal/installations/${iid}/wiki/rules/${ruleId}`,
      { method: "PATCH", body: JSON.stringify({ action }) }
    ),
  listWikiCandidates: (iid: number) =>
    request<WikiCandidates>(`/api/portal/installations/${iid}/wiki/candidates`),
  dismissWikiCandidate: (iid: number, candidateId: number) =>
    request<{ candidate_id: number; status: string }>(
      `/api/portal/installations/${iid}/wiki/candidates/${candidateId}/dismiss`,
      { method: "POST" }
    ),
  listAuditEvents: (
    iid: number,
    params?: { action?: string; actor?: string; q?: string; offset?: number; limit?: number }
  ) => {
    const qs = new URLSearchParams();
    if (params?.action) qs.set("action", params.action);
    if (params?.actor) qs.set("actor", params.actor);
    if (params?.q) qs.set("q", params.q);
    if (params?.offset != null) qs.set("offset", String(params.offset));
    if (params?.limit != null) qs.set("limit", String(params.limit));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return request<{
      events: AuditEvent[];
      total: number;
      limit: number;
      offset: number;
      has_more: boolean;
    }>(`/api/portal/installations/${iid}/audit${suffix}`);
  },
  listMembers: (iid: number) =>
    request<{ members: InstallationMember[] }>(`/api/portal/installations/${iid}/members`),
  upsertMember: (iid: number, githubLogin: string, role: Role) =>
    request<InstallationMember>(
      `/api/portal/installations/${iid}/members/${encodeURIComponent(githubLogin)}`,
      { method: "PUT", body: JSON.stringify({ role }) }
    ),
  deleteMember: (iid: number, githubLogin: string) =>
    request<{ github_login: string; deleted: boolean }>(
      `/api/portal/installations/${iid}/members/${encodeURIComponent(githubLogin)}`,
      { method: "DELETE" }
    ),
};
