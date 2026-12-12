# Functional Specification: Enterprise Multi-Tenant AI Code Review Harness

> **Superseded — historical reference only.** This single-agent design (`repo_embeddings`, `memory_update`) has been replaced by the [Platform spec](../spec.md) and the [Code](../code-agent/spec.md), [Wiki](../wiki-agent/spec.md), [PR Review](../review-agent/spec.md) and [Task](../task-orchestrator/spec.md) agent specs. Its webhook intake, failure handling, retention, audit and evaluation details have been carried into those documents. Do not implement from this file.

## 1. Goal & Scope

* **Objective:** Build an enterprise-grade, multi-tenant, self-hosted AI code review orchestration harness for codebase-aware reasoning using a single consolidated database stack (PostgreSQL + `pgvector`).
* **Core Value:** Low-latency, contextually aware security and logic reviews on incoming Pull Requests with strict tenant isolation, predictable cost controls, and measurable precision/recall before any prompt or model change ships.

**In scope (v1):**
* Multi-tenant GitHub App deployment (supporting multiple GitHub App installations across orgs, plus configurable GitHub Enterprise Server base URLs).
* Webhooks for `pull_request` (`opened`, `synchronize`, `reopened`, `closed`), `installation`, `installation_repositories`, and feedback-only events (`pull_request_review_thread`, `pull_request_review_comment`).
* Per-tenant configuration overrides, spend ceilings, fair-share worker scheduling, and audit/observability endpoints.

**Non-goals (v1):**
* Multi-provider VCS implementations (GitLab/Bitbucket — `provider` column is reserved, nothing implements it).
* Automated merge gating / required status checks beyond advisory review comments; conversational multi-turn reply threads; fine-tuning or RLHF loops; web UI beyond authenticated operator/admin diagnostics and health probes.

---

## 2. System Architecture

Asynchronous, event-driven, multi-tenant control plane. The web server only validates signatures, enforces webhook idempotency, persists PR/tenant state, and enqueues jobs; all heavy work (git operations, AST parsing, vector retrieval, LLM calls, GitHub publication) runs in isolated worker processes. Codebase memory (`repo_embeddings`) is written *only* on branch merge or explicit repo backfill—never from unmerged PRs—so review context always reflects trusted default-branch code.

```
 [GitHub Webhooks (Multi-Tenant)]
        │  (HMAC-SHA256 verified, delivery-id deduped, <2s ack)
        ▼
 ┌──────────────┐       ┌────────────────────────────────────────────────┐
 │   FastAPI    │ ────> │           PostgreSQL + pgvector                │
 │  Web Server  │       │  - Multi-tenant state (RLS / installation_id)  │
 └──────┬───────┘       │  - Vector memory: repo_embeddings (dim = cfg)  │
        │ (UPSERT job)  │  - Durable queue + per-tenant usage/feedback   │
        ▼               └────────────────────────────────────────────────┘
 ┌──────────────┐            ▲ dedicated pool          ▲ dedicated pool
 │  Worker(s)   │ <──────────┴─────────────────────────┘
 │  1..n procs  │   fair-share claim (FOR UPDATE SKIP LOCKED + per-tenant cap)
 └──────────────┘     - Ephemeral sandboxed git clone/diff + Tree-sitter AST
                      - Tenant-scoped pgvector ANN lookup (iterative scan)
                      - Prompt-cached LLM call + anchor validation
                      - GitHub Review API publish + atomic spend ledger
```

**Components:**

| Component | Responsibility | Notes |
|---|---|---|
| FastAPI webhook & API server | Verify HMAC, dedupe `X-GitHub-Delivery`, sync install/repo state, enqueue jobs, serve probes/admin API | Must ack GitHub within ~2s (§6.1). Separate `/healthz` (unauthenticated) from `/metrics` & `/admin/*` (authenticated). |
| `jobs` table (Postgres) | Durable fair-share queue, retries, lease recovery, dead-lettering | Plain SQL — `FOR UPDATE SKIP LOCKED` with per-tenant concurrency & rate-limit gating. |
| Worker | Ephemeral git fetch, prune/AST, vector retrieval, LLM review, GitHub publish, memory update | Holds no durable state; local git scratch dirs are sandboxed and cleaned up per job (or bounded LRU). Horizontally scalable. |
| PostgreSQL + `pgvector` | Tenant-isolated relational state, vector store, usage ledger, and job queue | Single cluster; separate connection pools for web, workers, and eval/reporting; `installation_id` scoping + optional RLS. |

---

## 3. Database Schema (PostgreSQL)

Every table storing tenant-owned data carries `installation_id` (directly or via cascade FK) to support strict query scoping, optional PostgreSQL Row-Level Security (`SET LOCAL app.current_installation_id`), and clean offboarding via `ON DELETE CASCADE`.

```sql
CREATE EXTENSION IF NOT EXISTS vector;

-- Multi-tenant GitHub App installations (one row per org/account install)
CREATE TABLE installations (
    id BIGINT PRIMARY KEY,              -- GitHub installation id
    account_login TEXT NOT NULL,
    account_type TEXT NOT NULL CHECK (account_type IN ('Organization', 'User')),
    github_api_url TEXT NOT NULL DEFAULT 'https://api.github.com', -- GHES support
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'suspended', 'deleted')),
    settings JSONB NOT NULL DEFAULT '{}'::jsonb, -- validated per-tenant overrides (§7)
    rate_limit_reset_at TIMESTAMPTZ,    -- non-null when GitHub API quota is exhausted
    last_webhook_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ DEFAULT now(),
    created_at TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE repositories (
    id BIGINT PRIMARY KEY,              -- GitHub repository id (stable across renames)
    installation_id BIGINT NOT NULL REFERENCES installations(id) ON DELETE CASCADE,
    full_name TEXT NOT NULL,            -- 'org/repo', display/fetch metadata
    default_branch TEXT NOT NULL DEFAULT 'main',
    provider TEXT NOT NULL DEFAULT 'github',
    embedding_model TEXT NOT NULL,      -- model that produced stored vectors
    embedding_status TEXT NOT NULL DEFAULT 'pending'
        CHECK (embedding_status IN ('pending', 'ready', 'backfilling')),
    is_active BOOLEAN NOT NULL DEFAULT true,
    updated_at TIMESTAMPTZ DEFAULT now(),
    created_at TIMESTAMPTZ DEFAULT now()
);
CREATE INDEX repositories_installation_idx ON repositories (installation_id);

-- Webhook delivery idempotency log (pruned after 7 days)
CREATE TABLE webhook_deliveries (
    delivery_id UUID PRIMARY KEY,       -- X-GitHub-Delivery header
    installation_id BIGINT,
    event TEXT NOT NULL,
    received_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX webhook_deliveries_received_idx ON webhook_deliveries (received_at);

-- One row per PR; head_sha is the latest seen sha (mutable on synchronize)
CREATE TABLE pull_requests (
    id BIGSERIAL PRIMARY KEY,
    installation_id BIGINT NOT NULL REFERENCES installations(id) ON DELETE CASCADE,
    repo_id BIGINT NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    pr_number INT NOT NULL,
    status TEXT NOT NULL CHECK (status IN
        ('pending', 'processing', 'completed', 'failed', 'closed')),
    head_sha TEXT NOT NULL,             -- latest webhook sha
    base_sha TEXT NOT NULL,             -- PR target base sha
    last_reviewed_sha TEXT,             -- sha the last successful review covered
    is_fork BOOLEAN NOT NULL DEFAULT false,
    error TEXT,                         -- last failure reason (null when healthy)
    updated_at TIMESTAMPTZ DEFAULT now(),
    created_at TIMESTAMPTZ DEFAULT now(),
    UNIQUE (repo_id, pr_number)
);
CREATE INDEX pull_requests_install_status_idx ON pull_requests (installation_id, status);

-- One row per live or shadow PR review run.
CREATE TABLE reviews (
    id BIGSERIAL PRIMARY KEY,
    installation_id BIGINT NOT NULL REFERENCES installations(id) ON DELETE CASCADE,
    pull_request_id BIGINT NOT NULL REFERENCES pull_requests(id) ON DELETE CASCADE,
    head_sha TEXT NOT NULL,
    prompt_version TEXT NOT NULL,       -- prompt template version used
    model TEXT NOT NULL,
    findings JSONB NOT NULL,            -- [{finding_id, file, line_start, line_end, category, severity, github_comment_id}]
    github_review_id BIGINT,            -- null when sink=capture (shadow runs)
    is_shadow BOOLEAN NOT NULL DEFAULT false,
    superseded BOOLEAN NOT NULL DEFAULT false,
    token_usage JSONB,                  -- {input, cached_input, output}
    cost_usd NUMERIC(12,6),
    created_at TIMESTAMPTZ DEFAULT now()
);
-- At most one active live review per (PR, head_sha); allows shadow runs + superseded history.
CREATE UNIQUE INDEX reviews_active_live_idx
    ON reviews (pull_request_id, head_sha)
    WHERE is_shadow = false AND superseded = false;

-- Online feedback signals correlated to specific findings (§9.4)
CREATE TABLE finding_feedback (
    id BIGSERIAL PRIMARY KEY,
    installation_id BIGINT NOT NULL REFERENCES installations(id) ON DELETE CASCADE,
    review_id BIGINT NOT NULL REFERENCES reviews(id) ON DELETE CASCADE,
    finding_id TEXT NOT NULL,
    github_comment_id BIGINT,
    signal TEXT NOT NULL CHECK (signal IN
        ('resolved', 'thumbs_up', 'thumbs_down', 'dismissed', 'deleted')),
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (review_id, finding_id, signal)
);

-- Atomic per-installation monthly spend ledger (§6.6)
CREATE TABLE installation_usage_monthly (
    installation_id BIGINT NOT NULL REFERENCES installations(id) ON DELETE CASCADE,
    month DATE NOT NULL,                -- UTC first day of month (YYYY-MM-01)
    input_tokens BIGINT NOT NULL DEFAULT 0,
    cached_input_tokens BIGINT NOT NULL DEFAULT 0,
    output_tokens BIGINT NOT NULL DEFAULT 0,
    embedding_tokens BIGINT NOT NULL DEFAULT 0,
    spend_usd NUMERIC(12,6) NOT NULL DEFAULT 0,
    ceiling_notified_at TIMESTAMPTZ,    -- prevents posting duplicate ceiling notices
    PRIMARY KEY (installation_id, month)
);

-- Code-structure memory, keyed per file within a repo
CREATE TABLE repo_embeddings (
    id BIGSERIAL PRIMARY KEY,
    installation_id BIGINT NOT NULL REFERENCES installations(id) ON DELETE CASCADE,
    repo_id BIGINT NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    file_path TEXT NOT NULL,
    summary TEXT NOT NULL,
    embedding_model TEXT NOT NULL,
    last_commit_sha TEXT,
    last_commit_at TIMESTAMPTZ,
    -- Dimension MUST match configured embedding model (§7);
    -- 1536 for OpenAI text-embedding-3-small.
    embedding vector(1536),
    updated_at TIMESTAMPTZ DEFAULT now(),
    UNIQUE (repo_id, file_path)
);
CREATE INDEX repo_embeddings_install_repo_idx ON repo_embeddings (installation_id, repo_id);

-- HNSW index for cosine ANN lookups. Workers must enable pgvector >= 0.8
-- hnsw.iterative_scan = relaxed_order so tenant/repo filtering never starves k results.
CREATE INDEX repo_embeddings_hnsw
    ON repo_embeddings USING hnsw (embedding vector_cosine_ops);

-- Durable fair-share job queue
CREATE TABLE jobs (
    id BIGSERIAL PRIMARY KEY,
    installation_id BIGINT NOT NULL REFERENCES installations(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('review', 'memory_update', 'repo_backfill')),
    priority INT NOT NULL DEFAULT 0,    -- review > memory_update > repo_backfill
    payload JSONB NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'running', 'done', 'dead')),
    attempts INT NOT NULL DEFAULT 0,
    max_attempts INT NOT NULL DEFAULT 3,
    run_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    locked_at TIMESTAMPTZ,
    locked_by TEXT,
    lock_token UUID,                    -- fencing token preventing stale worker overwrites
    last_error TEXT,
    created_at TIMESTAMPTZ DEFAULT now()
);

CREATE INDEX jobs_dispatch ON jobs (priority DESC, run_at ASC) WHERE status = 'pending';
CREATE INDEX jobs_install_status_idx ON jobs (installation_id, status);

-- At most one pending review job per PR: rapid pushes overwrite the pending payload
-- and reset attempts/run_at instead of piling up jobs.
CREATE UNIQUE INDEX one_pending_review_per_pr
    ON jobs ((payload->>'repo_id'), (payload->>'pr_number'))
    WHERE kind = 'review' AND status = 'pending';

-- Serialize memory/backfill work per repo to prevent out-of-order embedding overwrites.
CREATE UNIQUE INDEX one_active_memory_per_repo
    ON jobs ((payload->>'repo_id'))
    WHERE kind IN ('memory_update', 'repo_backfill') AND status IN ('pending', 'running');
```

**Note on scaling:** `embedding vector(1536)` is a constant required by `pgvector` DDL; deployments changing dimensions must run a schema migration (§7). At very high tenant counts (>10M rows in `repo_embeddings`), partition `repo_embeddings` by `HASH (installation_id)` so each partition maintains a smaller HNSW graph.

---

## 4. Core Workflows

### 4.0 Tenant & Repository Lifecycle (`installation`, `installation_repositories`)

1. **`installation.created` / `unsuspend`:** Upsert `installations` (`status = 'active'`), upsert included `repositories`, and enqueue a low-priority `repo_backfill` job per newly added active repository so day-1 PRs have codebase memory.
2. **`installation.suspend`:** Set `installations.status = 'suspended'`; workers skip suspended installations during job claim.
3. **`installation.deleted` / `installation_repositories.removed`:** Delete the `installation` or `repository` row; `ON DELETE CASCADE` immediately purges all tenant PRs, reviews, findings, jobs, and `repo_embeddings`.

### 4.1 Review Pipeline (`pull_request` `opened` / `synchronize` / `reopened` / `closed`)

1. **Webhook capture & validation.** FastAPI verifies `X-Hub-Signature-256` against the raw request body using constant-time comparison (`hmac.compare_digest`). It inserts `X-GitHub-Delivery` into `webhook_deliveries` (`ON CONFLICT DO NOTHING` — duplicate deliveries return `200 OK` immediately). Unknown or suspended installations are acked `200` and ignored; `installations.last_webhook_at` is updated.
2. **State init & cancellation.**
   * If `action == 'closed'` and `merged == false`: mark `pull_requests.status = 'closed'` and delete/cancel any `pending` `review` job for that PR.
   * For `opened` / `synchronize` / `reopened`: check the fork policy (§5) and monthly spend ceiling (§6.6). If `head_sha == last_reviewed_sha` (and prompt/config unchanged), return `200` without enqueueing. Otherwise upsert `pull_requests` (`status = 'pending'`, `head_sha`, `base_sha`, `is_fork`) and upsert a `review` job into `jobs`: on conflict with `one_pending_review_per_pr`, overwrite `payload` with the new `head_sha`, and reset `attempts = 0`, `run_at = now()`, `last_error = NULL`.
3. **Fair-share claim & staleness check.** Worker claims a job with a generated `lock_token` UUID (§4.3). It verifies `pull_requests.status != 'closed'`, `pull_requests.head_sha == job.head_sha`, and `last_reviewed_sha != job.head_sha`; otherwise it marks the job `done` without touching `pull_requests`. It then atomically sets `pull_requests.status = 'processing'` `WHERE id = :pr_id AND head_sha = :job_sha`.
4. **Sandboxed diff & prune.** Worker fetches the PR commits into an isolated ephemeral directory using a short-lived installation token (`core.hooksPath=/dev/null`, `-c protocol.file.allow=never`, symlink escape validation) and computes `git diff <merge_base> <head_sha>`.
   * Pruning drops files matching `prune.patterns` (lockfiles, vendored/generated code, binary/image assets, pure-markdown edits).
   * Files exceeding 8,000 diff tokens are **not** dropped blindly: supported languages are downgraded to a Tree-sitter AST structural summary of changed symbols/public surface (§6.2); unsupported large files (e.g., giant JSON/SQL) fall back to head/tail truncation or an explicit overflow entry.
   * Delete-only diffs or empty diffs after pruning mark the PR `completed` (`last_reviewed_sha = head_sha`) with no GitHub comment posted.
5. **Tenant-scoped context retrieval.** Check `repositories.embedding_model == cfg.embedding_model` and `embedding_status == 'ready'`. If mismatched or not ready, skip retrieval and log a warning (never mix models or fail the review). Otherwise, build a compact query string from changed file paths, hunk headers, and extracted AST symbol names, embed it, and run inside a worker transaction with `SET LOCAL hnsw.iterative_scan = 'relaxed_order'`:
   ```sql
   SELECT file_path, summary
   FROM repo_embeddings
   WHERE installation_id = :installation_id
     AND repo_id = :repo_id
     AND embedding IS NOT NULL
     AND embedding_model = :configured_model
     AND file_path <> ALL(:changed_files)
   ORDER BY embedding <=> :query_vector
   LIMIT :k;   -- default 3
   ```
6. **Prompt-cached LLM call.** Assemble messages in strict prefix-cache order:
   1. **System prefix (static, cached):** versioned review rubric + strict JSON output schema (`cache_control` / cached prefix).
   2. **Context block:** retrieved `repo_embeddings` summaries (sorted deterministically by `file_path` for cache stability within a PR).
   3. **User message:** pruned diff + AST summaries (capped to `review.token_budget`; overflow files dropped largest-first and listed under "Files not reviewed").
7. **Anchor validation & publication.**
   * Assign a stable `finding_id` (UUID/hash) to each finding and validate every `(file, line, side)` against the parsed diff hunks *before* calling GitHub. Invalid anchors are moved to the summary review body so GitHub never rejects the whole review with `422`.
   * Under `GitHubSink`: if ≤ 10 valid inline findings, post a single PR review with inline comments + summary; otherwise post one consolidated summary review. Embed `<!-- pg-swe-harness:finding_id=<id> -->` in each comment for feedback correlation (§9.4). If re-running the same SHA after a prior partial/bot review, minimize the superseded bot comments via GraphQL `minimizeComment` and mark the prior `reviews` row `superseded = true`.
   * Verify `jobs.lock_token == :lock_token` and `pull_requests.head_sha == :job_sha` before committing: insert `reviews`, update `installation_usage_monthly` atomically, set `pull_requests.status = 'completed'`, `last_reviewed_sha = head_sha`, and mark the job `done`.
8. **Failure path.** On unhandled error (while still holding `lock_token`), record `last_error` and apply retry/dead-letter rules (§4.3). Only when transitioning to `dead` does the worker set `pull_requests.status = 'failed'` (guarded by `head_sha = :job_sha`); no error comment is posted to GitHub.

### 4.2 Training / Memory Loop (`pull_request` `closed` with `merged == true` & `repo_backfill`)

1. **Trigger & serialization.** On `pull_request.closed` with `merged == true` (deduped via `webhook_deliveries`), enqueue a `memory_update` job with `(repo_id, base_sha, merge_commit_sha, merged_at)`. Because `one_active_memory_per_repo` allows one active memory job per repo, if a `memory_update` is already `running` for that repo, enqueueing updates/defers or chains cleanly after the active run; `repo_backfill` initializes all tracked files on `default_branch` when a repo is onboarded or its embedding model changes.
2. **Changed-file isolation.** Compute added, modified, renamed, and deleted paths across `base_sha..merge_commit_sha` (or via GitHub `GET /pulls/{n}/files`) so squash merges **and** rebase merges capture all commits in the PR.
3. **Summarization & rate control.** Generate concise structural summaries (responsibilities, exported contracts, key types, side effects) using `summary.model`, falling back to Tree-sitter AST summaries for large files. Process files sequentially/throttled with provider backoff so large merges cannot exhaust rate budgets.
4. **Monotonic vector upsert & cleanup.**
   ```sql
   INSERT INTO repo_embeddings (
       installation_id, repo_id, file_path, summary,
       embedding_model, last_commit_sha, last_commit_at, embedding
   )
   VALUES (
       :installation_id, :repo_id, :file_path, :summary,
       :embedding_model, :commit_sha, :commit_at, :embedding
   )
   ON CONFLICT (repo_id, file_path)
   DO UPDATE SET summary = EXCLUDED.summary,
                 embedding_model = EXCLUDED.embedding_model,
                 last_commit_sha = EXCLUDED.last_commit_sha,
                 last_commit_at = EXCLUDED.last_commit_at,
                 embedding = EXCLUDED.embedding,
                 updated_at = now()
   WHERE repo_embeddings.last_commit_at IS NULL
      OR repo_embeddings.last_commit_at <= EXCLUDED.last_commit_at;
   ```
   Deleted paths (and old paths from renames) are deleted from `repo_embeddings` scoped by `(installation_id, repo_id, file_path)`.

### 4.3 Fair-Share Job Dispatch & Crash Recovery

Workers poll Postgres without any external broker. To prevent one busy tenant from starving others ("noisy neighbor"), the claim query enforces:
* Installation is `'active'` and not in a GitHub rate-limit cooldown (`rate_limit_reset_at IS NULL OR rate_limit_reset_at <= now()`).
* Per-installation running job cap (`max_concurrent_per_install`, e.g., 3).
* Fair ordering favoring priority (`review` > `memory_update` > `repo_backfill`) and installations with fewer currently running jobs.

```sql
WITH running_per_install AS (
    SELECT installation_id, count(*) AS cnt
    FROM jobs
    WHERE status = 'running'
    GROUP BY installation_id
),
candidate AS (
    SELECT j.id
    FROM jobs j
    JOIN installations i ON i.id = j.installation_id
    LEFT JOIN running_per_install r ON r.installation_id = j.installation_id
    WHERE j.status = 'pending'
      AND j.run_at <= now()
      AND i.status = 'active'
      AND (i.rate_limit_reset_at IS NULL OR i.rate_limit_reset_at <= now())
      AND COALESCE(r.cnt, 0) < :max_concurrent_per_install
    ORDER BY j.priority DESC, COALESCE(r.cnt, 0) ASC, j.run_at ASC
    FOR UPDATE OF j SKIP LOCKED
    LIMIT 1
)
UPDATE jobs j
SET status = 'running',
    locked_at = now(),
    locked_by = :worker_id,
    lock_token = :lock_token,
    attempts = attempts + 1
FROM candidate
WHERE j.id = candidate.id
RETURNING j.id, j.installation_id, j.kind, j.payload, j.attempts, j.max_attempts, j.lock_token;
```

* **Fenced lease recovery:** A reaper loop inspects `status = 'running' AND locked_at < now() - interval '15 minutes'`.
  * If a newer `pending` `review` job or newer `pull_requests.head_sha` already superseded the stale job, the stale job is marked `done` (avoiding `one_pending_review_per_pr` constraint errors).
  * Otherwise, if `attempts >= max_attempts`, it moves to `dead`; else it resets to `pending` with `lock_token = NULL` and backoff `run_at`.
* **Rate-limit backoff vs. failure backoff:** Application/LLM errors increment `attempts` and use exponential backoff (`60s` / `5m` / `30m`). GitHub `403`/`429` rate-limit responses update `installations.rate_limit_reset_at` and reset the job to `pending` **without** consuming an attempt (`attempts = attempts - 1`) so healthy jobs don't dead-letter during rate-limit windows.
* **Retention:** `done` jobs and `webhook_deliveries` rows are pruned after 7 days; `dead` jobs are retained for operator inspection.

---

## 5. Multi-Tenancy, Security & Trust Boundaries

* **Strict Tenant Isolation:** Every query in the API and worker scopes by `installation_id`. For defense-in-depth, deployments can enable PostgreSQL Row-Level Security (RLS) on `repositories`, `pull_requests`, `reviews`, `finding_feedback`, `installation_usage_monthly`, `repo_embeddings`, and `jobs`, binding `app.current_installation_id` at transaction start.
* **Data Flow & Residency:** Repository code, diffs, and file summaries leave the deployment perimeter **only** to the configured `review.model`, `summary.model`, and `embedding.model` endpoints. Enterprise deployments can configure regional/private endpoints (e.g., AWS Bedrock, Azure OpenAI, self-hosted vLLM) with Zero-Data-Retention (ZDR) headers enabled. Telemetry, metrics, and application logs never contain raw source code, diffs, or webhook payloads.
* **Untrusted Repository & Fork PR Safety:**
  * Workers **never** execute code, package managers, or git hooks from reviewed repositories (`core.hooksPath=/dev/null`, `-c protocol.file.allow=never`). Tree-sitter runs purely in-memory on bounded file sizes with parse timeouts.
  * External fork PRs (`is_fork = true`) are controlled by a per-installation policy (`security.allow_fork_prs`, default `false` for private/enterprise repos; when `true`, fork diffs are reviewed without mutating `repo_embeddings`).
* **Secrets & Credentials:** GitHub App private keys live in a secrets manager / KMS. Installation access tokens (valid for 1 hour) are minted in memory, cached per `installation_id` with early refresh, and never written to Postgres or logs.
* **Auditability:** Tenant lifecycle actions, config overrides, spend-ceiling triggers, and admin API access emit structured audit logs (`actor`, `installation_id`, `action`, `timestamp`, `request_id`).

---

## 6. Guardrails

### 6.1 Event Loop & Noise Prevention
* Only `pull_request` (`opened`, `synchronize`, `reopened`) can enqueue `review` jobs.
* Feedback webhooks (`pull_request_review_thread`, `pull_request_review_comment`) **only** write to `finding_feedback` (§9.4) and can never enqueue reviews.
* Three-layer review dedupe: `webhook_deliveries` (`delivery_id`), webhook `head_sha == last_reviewed_sha` check, and worker `lock_token` + `head_sha` check.

### 6.2 Token, Size & Pruning Caps
* Files over 8,000 diff tokens switch from raw diff to Tree-sitter AST structural summary (with head/tail truncation fallback if no grammar exists).
* Per-review input budget (`review.token_budget`, default 60,000 tokens): overflow files are dropped largest-first and explicitly listed in the review summary so authors know what was skipped.
* `prune.patterns` defaults to lockfiles, vendored/generated directories, binaries, and pure-markdown edits, customizable per tenant while preventing accidental exclusion of sensitive paths unless explicitly configured.

### 6.3 Task Durability & Idempotency
* Retries up to `max_attempts` (default 3) with `60s / 5m / 30m` backoff; `dead` jobs surface via `/admin/status` and `/metrics`.
* Re-running a review for the same `head_sha` minimizes prior bot comments (GraphQL `minimizeComment`) and supersedes the old `reviews` row rather than spamming duplicate threads.

### 6.4 GitHub API Rate Limits
* Workers inspect `X-RateLimit-Remaining`, `X-RateLimit-Reset`, and `Retry-After` headers. Exhaustion sets `installations.rate_limit_reset_at`, pausing *all* jobs for that tenant across all workers simultaneously without starving other tenants.
* Inline comments are capped at 10 per review; memory backfills throttle requests per installation.

### 6.5 Database Pool Isolation
* Dedicated connection pools: Web API pool (fast ACKs), Worker pool (with `statement_timeout` e.g., 15s and HNSW iterative scan session config), and Admin/Eval pool. Vector ANN bursts cannot degrade webhook ingestion.

### 6.6 Per-Tenant Cost Controls
* Token usage and estimated USD cost are recorded atomically in `installation_usage_monthly` upon every LLM/embedding completion.
* Before claiming/running a `review` or `memory_update` job, workers check `spend_usd < effective_ceiling_usd`. When reached, new reviews are skipped for that tenant until the next UTC month (or ceiling increase), and a single notice comment is posted once (`ceiling_notified_at` prevents repeat spam).

---

## 7. Configuration & Model Portability

Global defaults live in deployment config; approved fields may be overridden per tenant in `installations.settings` (validated against an enterprise allowlist for models and max ceilings):

| Setting | Default | Tenant Override | Notes |
|---|---|---|---|
| `embedding.model` | `text-embedding-3-small` | No (cluster-wide) | Tied to `vector(dim)` DDL |
| `embedding.dimension` | `1536` | No (cluster-wide) | Must match `repo_embeddings.embedding` |
| `review.model` | deployment choice | Allowlisted | Main review LLM |
| `summary.model` | `gpt-4o-mini` | Allowlisted | Memory-loop summarizer |
| `review.context_k` | `3` | Yes (1–10) | Vector neighbors injected per review |
| `review.token_budget` | `60000` | Yes (capped) | Per-review input token cap |
| `prune.patterns` | lockfiles, vendors, binaries | Extendable | Glob patterns |
| `security.allow_fork_prs` | `false` | Yes | Whether external fork PRs are reviewed |
| `spend.ceiling_usd` | deployment default | Yes (<= max) | Monthly per-installation cap |
| `queue.max_concurrent_per_install` | `3` | Tier-based | Fair-share worker concurrency cap |
| `review.prompt_version` | deployment-pinned | Optional | Recorded in `reviews.prompt_version` |
| `eval.f1_tolerance` | `0.02` | No | Max F1 drop at promotion gate (§9.5) |
| `eval.max_fp_rate` | `0.25` | No | Max severity-weighted FP rate (§9.5) |

**Model Portability:** `repositories.embedding_model` and `repo_embeddings.embedding_model` record which model generated stored vectors. On model change, `repositories.embedding_status` transitions to `'backfilling'`, reviews safely degrade to running without vector context (never mixing models or crashing on dimension mismatch), and an explicit backfill re-summarizes/re-embeds all active repositories before dropping and rebuilding `repo_embeddings_hnsw`.

---

## 8. Observability, Health & Operator API

* **Unauthenticated Probes (zero tenant metadata exposed):**
  * `GET /healthz`: process alive.
  * `GET /readyz`: Postgres connection pool reachable.
* **Authenticated Operator Endpoints (`Bearer` / mTLS):**
  * `GET /admin/status`: per-installation queue depths (`pending`, `running`, `dead`), `failed` PR counts, active `rate_limit_reset_at`, `last_webhook_at`, and monthly spend vs. ceiling.
  * `GET /metrics` (Prometheus/OTel): webhook-to-review latency p50/p95 (tagged by `installation_id` tier), queue wait time, LLM cache hit ratio (`cached_input_tokens / input_tokens`), token spend by installation/model, and error rates by stage (`auth`, `git`, `prune`, `retrieval`, `llm`, `publish`).
* **Per-review Trace Log (metadata only, no code):** `delivery_id`, `installation_id`, `repo_id`, `pr_number`, `head_sha`, `lock_token`, `prompt_version`, prune stats, retrieval hit count, token usage, cache hit rate, latency, and posted comment count.

---

## 9. Evaluation Loop & Harness

Review quality balances **recall** (catching real security/logic bugs) against **precision** (minimizing false alarms that cause developers to mute the bot).

### 9.1 Design Principle: Same Pipeline, Different Sink

Evaluation drives the exact production pruning, retrieval, prompt assembly, and LLM client code—never a separate reimplementation:
* `GitHubSink` — posts to GitHub, sets `reviews.github_review_id` (production).
* `CaptureSink` — returns structured findings without calling GitHub:
  * In **shadow mode** (§9.6) on live PRs, writes to `reviews` with `is_shadow = true`, `github_review_id = NULL`.
  * In **offline CLI eval** (`eval run --suite <s> --config <c>`), writes case scores directly into `eval_runs` without polluting live `pull_requests`/`reviews` tables.

### 9.2 Golden Dataset

Three case sources, in priority order:
1. **Fix-reversal cases (ground truth from real history):** Starting from a merged bug-fix commit `F`, trace the bug-introducing commit(s) `B` via `git blame` / `git log -S` on `F`'s changed lines (not simply `F^`, which may be an unrelated commit). Construct the eval diff from the pre-fix state and derive `expected_findings` from `F`. **Leakage guard:** vector retrieval for a case runs against an isolated fixture embedding snapshot built at `fixture_ref` (pre-fix), never against post-fix `main`.
2. **Planted-bug & clean-PR fixtures:** Synthetic repos covering high-risk classes (SQLi, authz bypass, hardcoded secrets, off-by-one, race conditions, unchecked error paths) **plus clean negative PRs** (`expected_findings = []`) to measure false-positive rate directly.
3. **Retrieval cases:** Declare `relevant_files` required for a diff and measure `recall@k` of §4.1 step 5 in isolation (no LLM in loop).

```sql
CREATE TABLE eval_cases (
    id BIGSERIAL PRIMARY KEY,
    suite TEXT NOT NULL,                 -- 'security' | 'logic' | 'clean' | 'retrieval'
    name TEXT NOT NULL,
    fixture_ref TEXT NOT NULL,           -- repo fixture path / url + pinned pre-fix sha
    diff TEXT NOT NULL,
    expected_findings JSONB NOT NULL,    -- [{file, line_start, line_end, category, severity}]
    relevant_files JSONB,                -- retrieval suites only
    created_at TIMESTAMPTZ DEFAULT now(),
    UNIQUE (suite, name)
);

CREATE TABLE eval_runs (
    id BIGSERIAL PRIMARY KEY,
    suite TEXT NOT NULL,
    config JSONB NOT NULL,               -- model, prompt_version, context_k, prune patterns
    metrics JSONB NOT NULL,              -- precision, recall, f1, weighted_fp_rate, clean_fp_per_pr, anchor_validity, hallucination_rate, latency, tokens
    per_case JSONB NOT NULL,             -- per-case TP/FP/FN details
    created_at TIMESTAMPTZ DEFAULT now()
);
```

### 9.3 Scoring & Reproducibility

* **1-to-1 matching rule:** Findings are matched 1-to-1 (greedy/bipartite) against `expected_findings` on same file, overlapping line range, and matching category. Duplicate findings for the same expected bug count as `1 TP` and `(n - 1) FPs` so repetition cannot inflate recall.
* **Clean-PR handling:** Because F1 is undefined (`0/0`) when `expected_findings = []`, the `clean` suite reports `false_positives_per_pr` and severity-weighted FP rate separately from buggy-PR F1.
* **Additional quality metrics:** `anchor_validity` (% of findings resolving to valid diff hunk lines), `hallucination_rate` (% citing symbols/lines absent from the diff), `retrieval recall@k`, p50/p95 latency, and tokens per review.
* **Reproducibility:** `temperature = 0` and pinned model snapshots; suites execute `3x` at promotion time and the gate evaluates the **worst** of the 3 runs.

### 9.4 Online Eval (Live Signal from Real PRs)

Every posted comment embeds `<!-- pg-swe-harness:finding_id=<id> -->`, recorded in `reviews.findings` alongside `github_comment_id` and `prompt_version`. Feedback is captured into `finding_feedback` via two mechanisms (neither ever triggers a review):
1. **Webhooks:** `pull_request_review_thread` (`resolved` → `resolved`) and `pull_request_review_comment` (`deleted` → `deleted`).
2. **Reactions poller:** Because GitHub does not emit webhooks for PR comment emoji reactions, a lightweight periodic background task polls the GitHub Reactions API for active bot comments posted in the last 14 days to capture `👍` (`thumbs_up`) and `👎` (`thumbs_down`).

Signals aggregate into a rolling **precision proxy per `prompt_version`**. Degradation beyond threshold alerts operators; rollback is an instant config change pointing `review.prompt_version` to the prior version.

### 9.5 Promotion Gate

No prompt template, rubric, model, `context_k`, or default prune-pattern change promotes to production without:
1. Full offline eval (`security`, `logic`, `clean`, `retrieval`) written to `eval_runs` (3x runs).
2. Worst-of-3 comparison against the current production baseline: F1 >= `baseline - eval.f1_tolerance`, severity-weighted FP rate <= `eval.max_fp_rate`, and no regression in `clean_fp_per_pr` or `hallucination_rate`.
3. Passing audit sign-off before updating the production config pointer.

### 9.6 Shadow Mode (Post-v1 / Rollout Option)

Opt-in tenants or internal repos can run a candidate config via `CaptureSink` (`is_shadow = true`) alongside the production config on live PRs—measuring real-traffic findings, latency, and cache hit rates without exposing developers to unvalidated comments, bounded by the tenant's existing `installation_usage_monthly` spend controls (§6.6).
