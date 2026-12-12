# pg-swe-harness — Platform Specification

> **Agent specifications**
> * [Code Agent](./code-agent/spec.md): isolated git workspace, diff pruning, Tree-sitter AST fallback, `agent_code_embeddings` memory.
> * [Wiki Agent](./wiki-agent/spec.md): team-convention extraction, dedupe and lifecycle, `agent_wiki_knowledge` lookup.
> * [PR Review Agent](./review-agent/spec.md): context blending, prompt-cached LLM review, diff-hunk anchor validation, `GitHubSink` / `CaptureSink`.
> * [Task Orchestrator](./task-orchestrator/spec.md) *(draft)*: issue → sandboxed coding-agent run → tested draft PR.
>
> **Status:** v1 design. Sections marked *(Task Orchestrator, draft)* depend on the Task Orchestrator spec and may change with it.
>
> **Conventions:** "must" and "never" are requirements. "Should" is a strong default that a deployment may change with reason. `§n` refers to a section of this document unless a link says otherwise.

---

## 1. Goal and Scope

* **Objective:** A self-hosted, multi-tenant harness of cooperating AI agents for software engineering, with PostgreSQL + `pgvector` as its only stateful dependency.
* **Core value:** Fast, codebase-aware and convention-aware reviews of pull requests (security, logic, observability), and sandboxed implementation of issues, with strict tenant isolation, predictable cost and a measurable quality gate for every agent change.

**In scope (v1):**
* GitHub App deployment with many installations (organizations and users) and a per-installation GitHub Enterprise Server `github_api_url`.
* Webhooks: `pull_request` (`opened`, `synchronize`, `reopened`, `ready_for_review`, `edited`, `closed`), `installation`, `installation_repositories`, `repository`, and the feedback-only events `pull_request_review_thread` and `pull_request_review_comment`. Task intake adds `issues`, `issue_comment`, `projects_v2_item` and `check_suite` *(Task Orchestrator, draft)*.
* Per-tenant configuration overrides, monthly spend ceilings, fair-share scheduling, and an authenticated operator API.

**Non-goals (v1):**
* GitLab, Bitbucket or other VCS providers (the `provider` column is reserved; nothing implements it).
* Merge gating or required status checks. Reviews are advisory `COMMENT` reviews only.
* Conversational reply threads, fine-tuning or RLHF, and any web UI beyond the operator API and health probes.
* Agents merging, approving, or marking PRs ready for review.

---

## 2. Architecture

An asynchronous, event-driven control plane. The API server only verifies webhooks, deduplicates deliveries, records tenant and PR state, and enqueues jobs. All heavy work runs in stateless worker processes that claim jobs from Postgres.

```
 [GitHub webhooks, all tenants]
        │  HMAC-SHA256 verified · delivery-id deduped · acked < 2 s
        ▼
 ┌──────────────┐       ┌──────────────────────────────────────────────────────┐
 │   API server │ ────> │               PostgreSQL + pgvector                  │
 │   (FastAPI)  │       │  tenants · repos · PRs · reviews · feedback          │
 └──────┬───────┘       │  agent_code_embeddings · agent_wiki_knowledge        │
        │ enqueue       │  jobs · usage ledger · evals · tasks (draft)         │
        ▼               └──────────────────────────────────────────────────────┘
 ┌──────────────┐             ▲ worker pool             ▲ eval/reporting pool
 │  Workers     │ ────────────┘                         │
 │  1..n procs  │   fair-share claim (SKIP LOCKED, per-tenant caps, serial keys)
 └──────┬───────┘
        ├──► review job
        │      ├── [Code Agent]  ┐ asyncio.gather ──► CodeContextPayload
        │      ├── [Wiki Agent]  ┘                ──► WikiGuardrailsPayload
        │      └── [PR Review Agent] blends both  ──► GitHubSink | CaptureSink
        │
        ├──► PR merged into the default branch
        │      ├── code_memory_update ──► Code Agent writes agent_code_embeddings
        │      └── wiki_memory_update ──► Wiki Agent writes agent_wiki_knowledge
        │
        └──► task_start / task_finalize (Task Orchestrator, draft)
               └── launches one ephemeral sandbox per run; egress via allowlist proxy;
                   model calls via the LLM gateway; the worker, not the sandbox, pushes
```

**Why fan out inside one review job?** Running the Code and Wiki agents concurrently inside a single claimed `review` job avoids a cross-worker queue hop per stage and leaves no partially built state to recover. Learning on merge runs as two separate jobs so it never delays a review.

**Components**

| Component | Responsibility | Notes |
|---|---|---|
| API server | Verify HMAC, dedupe deliveries, sync tenant/repo/PR state, enqueue jobs, serve probes and the operator API | Must ack within 2 s. Does no git, LLM or vector work |
| Workers | Claim and run jobs; run periodic maintenance loops (§5.5) | Stateless and horizontally scalable. Scratch directories are per job and always removed |
| PostgreSQL + `pgvector` | Relational state, vector memory, job queue, usage ledger, evals | One cluster. Separate pools for API, workers and eval/reporting (§7) |
| LLM gateway *(Task Orchestrator, draft)* | Proxies sandbox model calls, injects the real key, meters and caps spend | Sandboxes never hold provider keys |
| Egress proxy *(Task Orchestrator, draft)* | Allowlisted outbound access for sandboxes | No other egress from sandboxes |

---

## 3. Database Schema

Every tenant-owned table carries `installation_id`. This supports mandatory query scoping, optional Row-Level Security (`SET LOCAL app.current_installation_id`), and immediate offboarding through `ON DELETE CASCADE`. Agent-owned tables are marked; their behavior is specified in the owning agent's spec. The Task Orchestrator's tables (`tasks`, `task_runs`) are defined in the [Task Orchestrator spec §2](./task-orchestrator/spec.md#2-owned-storage).

```sql
CREATE EXTENSION IF NOT EXISTS vector;   -- pgvector >= 0.8 (iterative index scans)

-- One row per GitHub App installation. Rows are deleted, not soft-deleted, on uninstall.
CREATE TABLE installations (
    id BIGINT PRIMARY KEY,              -- GitHub installation id
    account_login TEXT NOT NULL,
    account_type TEXT NOT NULL CHECK (account_type IN ('Organization', 'User')),
    github_api_url TEXT NOT NULL DEFAULT 'https://api.github.com',
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'suspended')),
    settings JSONB NOT NULL DEFAULT '{}'::jsonb, -- validated per-tenant overrides (§9)
    rate_limit_reset_at TIMESTAMPTZ,    -- GitHub quota cooldown shared by all workers
    last_webhook_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE repositories (
    id BIGINT PRIMARY KEY,              -- GitHub repository id (stable across renames)
    installation_id BIGINT NOT NULL REFERENCES installations(id) ON DELETE CASCADE,
    full_name TEXT NOT NULL,            -- 'org/repo', updated on rename
    default_branch TEXT NOT NULL DEFAULT 'main',
    provider TEXT NOT NULL DEFAULT 'github',
    is_active BOOLEAN NOT NULL DEFAULT true, -- false when archived; inactive repos get no jobs
    embedding_model TEXT NOT NULL,      -- model that produced this repo's stored vectors
    embedding_status TEXT NOT NULL DEFAULT 'pending'
        CHECK (embedding_status IN ('pending', 'backfilling', 'ready')),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX repositories_installation_idx ON repositories (installation_id);

-- Webhook delivery idempotency log (pruned after 7 days)
CREATE TABLE webhook_deliveries (
    source TEXT NOT NULL DEFAULT 'github' CHECK (source IN ('github', 'jira')),
    delivery_id TEXT NOT NULL,          -- X-GitHub-Delivery, or the Jira webhook identifier
    installation_id BIGINT,             -- null for deliveries from unknown installations
    event TEXT NOT NULL,
    received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (source, delivery_id)
);
CREATE INDEX webhook_deliveries_received_idx ON webhook_deliveries (received_at);

-- One row per PR. head_sha/base_sha are the latest seen values.
CREATE TABLE pull_requests (
    id BIGSERIAL PRIMARY KEY,
    installation_id BIGINT NOT NULL REFERENCES installations(id) ON DELETE CASCADE,
    repo_id BIGINT NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    pr_number INT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    base_ref TEXT NOT NULL,             -- target branch name
    status TEXT NOT NULL CHECK (status IN
        ('pending', 'processing', 'completed', 'skipped', 'failed', 'closed')),
    head_sha TEXT NOT NULL,
    base_sha TEXT NOT NULL,
    last_reviewed_sha TEXT,             -- head the last successful live review covered
    is_fork BOOLEAN NOT NULL DEFAULT false,
    is_draft BOOLEAN NOT NULL DEFAULT false,
    is_agent_authored BOOLEAN NOT NULL DEFAULT false, -- opened by the Task Orchestrator
    error TEXT,                         -- reason for 'failed' or 'skipped'; null otherwise
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (repo_id, pr_number)
);
CREATE INDEX pull_requests_install_status_idx ON pull_requests (installation_id, status);

-- Owned by the PR Review Agent: one row per live or shadow review
CREATE TABLE reviews (
    id BIGSERIAL PRIMARY KEY,
    installation_id BIGINT NOT NULL REFERENCES installations(id) ON DELETE CASCADE,
    pull_request_id BIGINT NOT NULL REFERENCES pull_requests(id) ON DELETE CASCADE,
    head_sha TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    model TEXT NOT NULL,
    findings JSONB NOT NULL,            -- [{finding_id, file, line_start, line_end, side, category,
                                        --   severity, title, cited_rule_ids, posted_inline, github_comment_id}]
    cited_rule_ids BIGINT[] NOT NULL DEFAULT '{}', -- union of findings[*].cited_rule_ids
    github_review_id BIGINT,            -- null for shadow reviews
    is_shadow BOOLEAN NOT NULL DEFAULT false,
    superseded BOOLEAN NOT NULL DEFAULT false,
    token_usage JSONB,                  -- {input, cached_input, output, embedding}
    cost_usd NUMERIC(12,6),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX reviews_active_live_idx
    ON reviews (pull_request_id, head_sha)
    WHERE is_shadow = false AND superseded = false;

-- Owned by the PR Review Agent: online feedback on posted findings
CREATE TABLE finding_feedback (
    id BIGSERIAL PRIMARY KEY,
    installation_id BIGINT NOT NULL REFERENCES installations(id) ON DELETE CASCADE,
    review_id BIGINT NOT NULL REFERENCES reviews(id) ON DELETE CASCADE,
    finding_id TEXT NOT NULL,
    github_comment_id BIGINT,
    signal TEXT NOT NULL CHECK (signal IN
        ('fixed', 'dismissed', 'thumbs_up', 'thumbs_down', 'deleted')),
    actor_login TEXT,                   -- human who produced the signal
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    wiki_applied_at TIMESTAMPTZ,        -- set once the Wiki Agent has applied this signal
    UNIQUE (review_id, finding_id, signal)
);
CREATE INDEX finding_feedback_unapplied_idx
    ON finding_feedback (installation_id) WHERE wiki_applied_at IS NULL;

-- Monthly spend ledger shared by every agent (§8)
CREATE TABLE installation_usage_monthly (
    installation_id BIGINT NOT NULL REFERENCES installations(id) ON DELETE CASCADE,
    month DATE NOT NULL,                -- UTC first day of month
    input_tokens BIGINT NOT NULL DEFAULT 0,
    cached_input_tokens BIGINT NOT NULL DEFAULT 0,
    output_tokens BIGINT NOT NULL DEFAULT 0,
    embedding_tokens BIGINT NOT NULL DEFAULT 0,
    spend_usd NUMERIC(12,6) NOT NULL DEFAULT 0,
    ceiling_notified_at TIMESTAMPTZ,    -- at most one ceiling notice per month
    PRIMARY KEY (installation_id, month)
);

-- Owned by the Code Agent: per-file structural memory of the default branch
CREATE TABLE agent_code_embeddings (
    id BIGSERIAL PRIMARY KEY,
    installation_id BIGINT NOT NULL REFERENCES installations(id) ON DELETE CASCADE,
    repo_id BIGINT NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    file_path TEXT NOT NULL,
    functional_summary TEXT NOT NULL,
    embedding_model TEXT NOT NULL,
    last_commit_sha TEXT,
    last_commit_at TIMESTAMPTZ,
    code_vector vector(1536),           -- dimension fixed by embedding.dimension (§9.2)
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (repo_id, file_path)
);
CREATE INDEX agent_code_embeddings_install_repo_idx
    ON agent_code_embeddings (installation_id, repo_id);
CREATE INDEX agent_code_embeddings_hnsw
    ON agent_code_embeddings USING hnsw (code_vector vector_cosine_ops);

-- Owned by the Wiki Agent: org-wide (repo_id IS NULL) and repo-scoped team rules
CREATE TABLE agent_wiki_knowledge (
    id BIGSERIAL PRIMARY KEY,
    installation_id BIGINT NOT NULL REFERENCES installations(id) ON DELETE CASCADE,
    repo_id BIGINT REFERENCES repositories(id) ON DELETE CASCADE,
    source_type TEXT NOT NULL CHECK (source_type IN ('merged_pr', 'review_feedback', 'manual_doc')),
    source_pr_number INT,
    topic_category VARCHAR(100) NOT NULL,
    rule_description TEXT NOT NULL CHECK (char_length(rule_description) <= 280),
    rule_hash TEXT NOT NULL,            -- sha256 of the normalized description
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'superseded', 'deprecated')),
    status_reason TEXT CHECK (status_reason IN ('evolved', 'feedback', 'operator')),
    superseded_by BIGINT REFERENCES agent_wiki_knowledge(id) ON DELETE SET NULL,
    reinforcement_count INT NOT NULL DEFAULT 1,
    confidence NUMERIC(4,3) NOT NULL DEFAULT 0.700 CHECK (confidence BETWEEN 0 AND 1),
    embedding_model TEXT NOT NULL,
    wiki_vector vector(1536),
    last_reinforced_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX agent_wiki_install_repo_status_idx
    ON agent_wiki_knowledge (installation_id, repo_id, status);
CREATE UNIQUE INDEX agent_wiki_active_hash_idx
    ON agent_wiki_knowledge (installation_id, COALESCE(repo_id, 0), rule_hash)
    WHERE status = 'active';
CREATE INDEX agent_wiki_knowledge_hnsw
    ON agent_wiki_knowledge USING hnsw (wiki_vector vector_cosine_ops);

-- Durable fair-share job queue (§5)
CREATE TABLE jobs (
    id BIGSERIAL PRIMARY KEY,
    installation_id BIGINT NOT NULL REFERENCES installations(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN
        ('review', 'code_memory_update', 'wiki_memory_update', 'repo_backfill',
         'wiki_reembed', 'task_start', 'task_finalize')),
    priority INT NOT NULL,              -- see §5.1
    serial_key TEXT,                    -- jobs sharing a key never run concurrently (§5.2)
    payload JSONB NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'running', 'done', 'dead')),
    attempts INT NOT NULL DEFAULT 0,
    max_attempts INT NOT NULL DEFAULT 3,
    run_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    locked_at TIMESTAMPTZ,              -- lease start; renewed by heartbeat
    locked_by TEXT,
    lock_token UUID,                    -- fencing token for every state change
    last_error TEXT,
    finished_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX jobs_dispatch ON jobs (priority DESC, run_at ASC) WHERE status = 'pending';
CREATE INDEX jobs_install_status_idx ON jobs (installation_id, status);
CREATE UNIQUE INDEX jobs_one_pending_per_key
    ON jobs (serial_key) WHERE status = 'pending' AND serial_key IS NOT NULL;
CREATE UNIQUE INDEX jobs_one_running_per_key
    ON jobs (serial_key) WHERE status = 'running' AND serial_key IS NOT NULL;

-- Evaluation harness (§11)
CREATE TABLE eval_cases (
    id BIGSERIAL PRIMARY KEY,
    agent TEXT NOT NULL CHECK (agent IN ('code', 'wiki', 'review', 'task')),
    suite TEXT NOT NULL,
    name TEXT NOT NULL,
    fixture_ref TEXT NOT NULL,          -- fixture repo + pinned SHA (pre-fix for fix-reversal cases)
    input_payload JSONB NOT NULL,
    expected_output JSONB NOT NULL,     -- schema defined per agent spec
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (agent, suite, name)
);

CREATE TABLE eval_runs (
    id BIGSERIAL PRIMARY KEY,
    agent TEXT NOT NULL CHECK (agent IN ('code', 'wiki', 'review', 'task')),
    suite TEXT NOT NULL,
    candidate_id TEXT NOT NULL,         -- groups the runs of one candidate config
    config JSONB NOT NULL,              -- model, prompt_version, k values, prune patterns, runner …
    metrics JSONB NOT NULL,
    per_case JSONB NOT NULL,
    is_baseline BOOLEAN NOT NULL DEFAULT false, -- set on the runs of the promoted config
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
```

**pgvector notes**
* Every vector query must run inside a transaction that first executes `SET LOCAL hnsw.iterative_scan = 'relaxed_order'`. Without it, the HNSW index returns the global top `ef_search` rows and the `installation_id` / `repo_id` filters can leave fewer than `k` results.
* Every vector query must also filter on `embedding_model = :configured_model`, so vectors from two models are never compared.
* At more than ~10M rows, hash-partition `agent_code_embeddings` and `agent_wiki_knowledge` by `installation_id` so each partition has a smaller HNSW graph.

---

## 4. Event Intake and Tenant Lifecycle

### 4.1 Webhook intake (API server)

1. Verify `X-Hub-Signature-256` over the raw body with a constant-time compare. During secret rotation, both the current and the previous secret are accepted. Failures return `401` and are not recorded.
2. Insert `(source, delivery_id)` into `webhook_deliveries` with `ON CONFLICT DO NOTHING`. A duplicate returns `200` and does nothing else.
3. Unknown installations (other than `installation.created`) and suspended installations are acked `200` and ignored. Otherwise update `installations.last_webhook_at`.
4. Apply the event (§4.2, §4.3) in one short transaction, then return `200`. The handler never calls GitHub or an LLM.

### 4.2 Tenant and repository lifecycle

| Event | Effect |
|---|---|
| `installation.created`, `installation.unsuspend` | Upsert `installations` (`status = 'active'`) and its repositories; enqueue `repo_backfill` for each active repository |
| `installation.suspend` | `status = 'suspended'`; the claim query skips the tenant's jobs |
| `installation.deleted` | Delete the installation row. Cascades purge all tenant data, including embeddings and rules |
| `installation_repositories.added` | Upsert the repositories; enqueue `repo_backfill` for each |
| `installation_repositories.removed` | Delete the repository rows (cascade) |
| `repository.renamed` / `transferred` | Update `full_name` (the id is stable) |
| `repository.edited` with a new default branch | Update `default_branch`; enqueue `repo_backfill`, because code memory describes the old branch |
| `repository.archived` / `unarchived` | Set `is_active` false / true; cancel pending jobs for an archived repo |

### 4.3 Pull request events

| Action | Effect |
|---|---|
| `opened`, `reopened`, `synchronize`, `ready_for_review`, `edited` (only when the base branch changed) | Upsert `pull_requests` (`head_sha`, `base_sha`, `base_ref`, `title`, `is_fork`, `is_draft`). Then apply the review gate below |
| `closed`, `merged = false` | `status = 'closed'`; delete any pending `review` job for the PR |
| `closed`, `merged = true` | As above. If `base_ref == default_branch`, enqueue `code_memory_update` and `wiki_memory_update` (§5.2 coalescing). Notify the Task Orchestrator if the PR is agent-authored *(draft)* |

**Review gate** (in order; the first match wins):
1. Repo inactive → ignore.
2. `is_fork` and `security.allow_fork_prs = false` → `status = 'skipped'`, `error = 'fork_policy'`.
3. `is_draft` and `review.include_drafts = false` → ignore (the later `ready_for_review` will enqueue).
4. `head_sha == last_reviewed_sha` → ignore (re-runs for the same head go through `POST /admin/reviews/rerun`).
5. Otherwise `status = 'pending'` and upsert a `review` job (§5.2).

Only these `pull_request` actions enqueue reviews. Feedback events (`pull_request_review_thread`, `pull_request_review_comment`) and the reactions poller write only to `finding_feedback` and can never enqueue a review, so the bot's own comments cannot start a loop.

---

## 5. Job Queue

Workers poll Postgres directly; there is no external broker.

### 5.1 Job kinds

| Kind | Priority | `serial_key` | Owner |
|---|---|---|---|
| `task_finalize` | 12 | none (idempotent by run status) | Task Orchestrator *(draft)* |
| `review` | 10 | `review:<repo_id>:<pr_number>` | Review job (§6) |
| `code_memory_update` | 5 | `code:<repo_id>` | Code Agent |
| `wiki_memory_update` | 5 | `wiki:<repo_id>` | Wiki Agent |
| `task_start` | 3 | `task:<task_id>` | Task Orchestrator *(draft)* |
| `repo_backfill` | 1 | `code:<repo_id>` | Code Agent |
| `wiki_reembed` | 1 | `wiki_reembed:<installation_id>` | Wiki Agent |

`task_finalize` outranks reviews because it holds a worker for seconds and a finished sandbox result should not wait behind review traffic.

### 5.2 Serialization and coalescing

At most one pending and one running job may exist per `serial_key` (two partial unique indexes). Enqueueing uses `INSERT … ON CONFLICT` against `jobs_one_pending_per_key`:

| New job | Pending job with the same key | Result |
|---|---|---|
| `review` | `review` | Overwrite `payload` with the new head; reset `attempts = 0`, `run_at = now()`, `last_error = NULL` |
| `code_memory_update` | `code_memory_update` | Append the merge to `payload.merges[]` |
| `code_memory_update` | `repo_backfill` | No-op: the backfill reads the branch head when it runs |
| `repo_backfill` | `code_memory_update` | Replace the pending job with the backfill |
| `wiki_memory_update` | `wiki_memory_update` | Append the merged PR to `payload.merges[]` |
| any other | same kind | No-op |

A pending job never runs while a running job holds the same key (claim query below). A new push therefore waits for the current review of that PR to finish; the running review then fails its staleness fence and publishes nothing (§6).

### 5.3 Fair-share claim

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
      AND (j.serial_key IS NULL OR NOT EXISTS (
            SELECT 1 FROM jobs s
            WHERE s.serial_key = j.serial_key AND s.status = 'running'))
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

`:max_concurrent_per_install` is the tenant's `queue.max_concurrent_per_install`; in practice the query joins it from the tenant's tier. Two workers racing for the same `serial_key` cause a unique violation on `jobs_one_running_per_key` for one of them; that worker rolls back and claims again. The per-installation cap is approximate under concurrent claims and may be exceeded by at most the number of workers claiming at the same instant.

### 5.4 Leases, retries and rate limits

* **Fencing:** Every update to a claimed job, and every state change it makes elsewhere, must assert `id = :job_id AND lock_token = :lock_token AND status = 'running'`. Zero rows updated means the lease was lost: stop and discard the work.
* **Heartbeat:** A running job renews `locked_at` every 30 s (fenced). Long jobs such as `repo_backfill` must also checkpoint progress into `payload` so a retry resumes rather than restarts.
* **Reaper:** A job is stale when `status = 'running' AND locked_at < now() - queue.lease_timeout` (default 5 min). If a pending job holds the same `serial_key`, the stale job is coalesced into it (memory kinds) or marked `done` (reviews). Otherwise it returns to `pending` with `lock_token = NULL` and backoff `run_at`, or goes to `dead` if `attempts >= max_attempts`.
* **Backoff:** Failures retry after 60 s, 5 min, then 30 min.
* **GitHub rate limits:** Workers read `X-RateLimit-Remaining`, `X-RateLimit-Reset` and `Retry-After`. A `403`/`429` rate-limit response sets `installations.rate_limit_reset_at`, which pauses all of that tenant's jobs on every worker, and returns the job to `pending` with `attempts = attempts - 1` so the claim's increment is undone.
* **Dead jobs:** For `review`, moving to `dead` also sets `pull_requests.status = 'failed'` with `error` (guarded by `head_sha = :job_head_sha`). Nothing is posted to GitHub on failure.
* **Retention:** `done` jobs and `webhook_deliveries` rows are deleted after 7 days. `dead` jobs are kept for 30 days for inspection.

### 5.5 Periodic maintenance

Each of these loops runs in workers under a Postgres advisory lock (`pg_try_advisory_lock`), so exactly one worker runs it at a time:

| Loop | Interval | Spec |
|---|---|---|
| Job reaper | 1 min | §5.4 |
| Retention pruning | 1 h | §5.4 |
| Reactions poller | 15 min | [Review Agent §5](./review-agent/spec.md#5-online-feedback) |
| Wiki feedback aggregation | 1 h | [Wiki Agent §5.3](./wiki-agent/spec.md#53-feedback-and-operator-governance) |
| Sandbox reaper *(draft)* | 1 min | [Task Orchestrator §11](./task-orchestrator/spec.md#11-job-kinds-states-and-failure-handling) |

---

## 6. Review Job Flow

A claimed `review` job runs these steps. The agent specs define steps 4–6.

1. **Staleness check.** Load the PR. If `status = 'closed'`, `head_sha != payload.head_sha`, or `last_reviewed_sha == payload.head_sha` (and the job is not a forced re-run), mark the job `done` without touching the PR.
2. **Spend check.** If the tenant is over its ceiling, apply §8.2 and stop.
3. **Mark processing.** `UPDATE pull_requests SET status = 'processing' WHERE id = :pr_id AND head_sha = :job_head_sha`.
4. **Shared inputs.** Fetch the PR's changed-file list once (`GET /pulls/{n}/files`: path, status, previous path) and pass it to both agents, so the Wiki Agent does not wait for the Code Agent.
5. **Fan-out.** `asyncio.gather` the [Code Agent read path](./code-agent/spec.md#3-read-path-review-context) and the [Wiki Agent read path](./wiki-agent/spec.md#3-read-path-rule-lookup), each with a timeout (`code_agent` 60 s, `wiki_agent` 10 s).
   * A Wiki Agent failure or timeout degrades to empty rules with `retrieval_skipped_reason = 'error'`. It never fails the review.
   * A Code Agent failure fails the job (normal retry), because there is nothing to review without the diff.
6. **Review and publish** through the [PR Review Agent](./review-agent/spec.md). Publishing commits the `reviews` row, sets `pull_requests.status = 'completed'`, `last_reviewed_sha`, `error = NULL`, and marks the job `done`, all fenced by `lock_token` and `head_sha`.
7. **Post-review hooks.** If the PR is agent-authored, notify the Task Orchestrator so it can decide whether to iterate *(draft)*.

Every model and embedding call records usage as it completes (§8.1), whether or not the job later succeeds.

---

## 7. Security and Tenancy

* **Tenant isolation:** Every query in the API and workers filters by `installation_id`. Deployments may additionally enable RLS on every tenant-owned table, with `app.current_installation_id` bound at transaction start. Workers use a role without `BYPASSRLS`.
* **Connection pools:** Separate pools for the API (fast acks), workers (`statement_timeout = 15s`), and eval/reporting, so vector query bursts cannot slow webhook intake.
* **Data residency:** Source code, diffs and summaries leave the deployment only to the configured `review.model`, `summary.model` and `embedding.model` endpoints (and, for tasks, through the LLM gateway). Regional or private endpoints (for example AWS Bedrock, Azure OpenAI or self-hosted vLLM) and zero-data-retention options are supported. Logs, metrics and traces never contain source code, diffs, issue text or webhook bodies.
* **Untrusted code:** The review and memory paths never execute repository code, package managers or git hooks (`core.hooksPath=/dev/null`, `-c protocol.file.allow=never`, symlink-escape checks). Tree-sitter parses in memory with size and time limits. Repository code runs **only** inside Task Orchestrator sandboxes *(draft)*, which hold no write or cloud credentials.
* **Untrusted text sent to models:** Diffs, PR titles and descriptions, issue text and review comments are untrusted. Prompts place them in delimited data blocks after the instructions. Because the Review Agent can only post advisory comments, a successful injection can at worst suppress or add findings; the Wiki Agent's extraction defenses are in its spec.
* **Fork PRs:** Off by default (`security.allow_fork_prs = false`). When enabled, fork diffs are reviewed like any other. A merged fork PR updates code memory (its code is now on the default branch) but the Wiki Agent learns only from comments by users with write access, never from the fork author's PR text.
* **Secrets:** GitHub App private keys and webhook secrets live in a secrets manager or KMS. Installation tokens (1 hour validity) are minted in memory, cached per installation with refresh 5 minutes before expiry, and never written to Postgres or logs.
* **Audit log:** Tenant lifecycle changes, settings changes, spend-ceiling events, wiki rule overrides and all operator API calls emit structured audit events (`actor`, `installation_id`, `action`, `timestamp`, `request_id`).

---

## 8. Spend Controls

### 8.1 Metering

* Every LLM and embedding call adds its token counts and USD cost to `installation_usage_monthly` as soon as it completes, in its own short transaction (`INSERT … ON CONFLICT DO UPDATE SET x = x + EXCLUDED.x`). Usage is never fenced or rolled back: the money is spent even if the job later fails.
* Cost is computed from the deployment's `pricing` table (per model: input, cached input, output and embedding price per million tokens).
* Per-review and per-task-run totals are also stored on `reviews` and `task_runs` for attribution.

### 8.2 Ceilings

* `effective_ceiling_usd = min(settings.spend.ceiling_usd or deployment default, deployment max)`.
* Before any model call, a job checks `spend_usd < effective_ceiling_usd` for the current UTC month. When the tenant is at or over the ceiling:
  * `review`: mark the job `done`, set `pull_requests.status = 'skipped'`, `error = 'spend_ceiling'`, and post one notice comment per month on the first affected PR (guarded by `ceiling_notified_at`).
  * memory, backfill and re-embed jobs: return to `pending` with `run_at` = the first instant of the next UTC month, without consuming an attempt.
  * `task_start` *(draft)*: as defined in the Task Orchestrator spec.
* The ceiling is soft for review and memory work: jobs already running may overshoot by at most their own cost. Task sandboxes are hard-capped by the LLM gateway.

---

## 9. Configuration

Global defaults live in deployment config. Fields marked overridable may be set per tenant in `installations.settings` through `PUT /admin/installations/{id}/settings`, which validates against a schema and allowlists, rejects unknown keys, and writes an audit event.

### 9.1 Settings

| Setting | Default | Tenant override | Notes |
|---|---|---|---|
| `embedding.model` | `text-embedding-3-small` | No | Cluster-wide; see §9.2 |
| `embedding.dimension` | `1536` | No | Must match the `vector(n)` columns |
| `review.model` | deployment choice | From allowlist | PR Review Agent |
| `summary.model` | deployment choice (a small, low-cost model) | From allowlist | Code and Wiki summarization and extraction |
| `review.prompt_version` | deployment-pinned | Optional | Recorded on every review |
| `review.token_budget` | `60000` | Yes (capped) | Total input tokens per review |
| `review.max_inline_comments` | `10` | Yes (1–25) | Excess findings go in the review body |
| `review.post_when_clean` | `false` | Yes | Post a short summary when there are no findings |
| `review.include_drafts` | `true` | Yes | Must stay `true` for repos using the Task Orchestrator |
| `code.context_k` | `3` | Yes (1–10) | Code neighbors per review |
| `code.ast_threshold_tokens` | `8000` | No | Per-file diff size that triggers the AST summary |
| `code.backfill_max_files` | `5000` | Yes (capped) | Files summarized per backfill, newest first |
| `wiki.org_rules_k` | `5` | Yes (0–15) | Org-wide rules per review |
| `wiki.repo_rules_k` | `5` | Yes (0–15) | Repo rules per review |
| `wiki.min_confidence` | `0.50` | Yes (0.30–0.90) | Rules below this are not injected |
| `wiki.max_context_tokens` | `4000` | No | Cap on injected rule text |
| `prune.patterns` | lockfiles, vendored and generated code, binaries | Extend only | Glob patterns |
| `security.allow_fork_prs` | `false` | Yes | |
| `spend.ceiling_usd` | deployment default | Yes (≤ deployment max) | Monthly, per installation |
| `queue.max_concurrent_per_install` | `3` | By tier | Running jobs per tenant |
| `queue.lease_timeout` | `5m` | No | Heartbeat-based (§5.4) |
| `feedback.poll_window_days` | `14` | No | Reactions poller window |
| `pricing.<model>` | deployment | No | Per-million-token prices |
| `eval.f1_tolerance` | `0.02` | No | Promotion gate (§11) |
| `eval.max_fp_rate` | `0.25` | No | Promotion gate (§11) |
| `agent.*`, `task.*` | see Task Orchestrator spec | | *(draft)* [Task Orchestrator §13.1](./task-orchestrator/spec.md#131-configuration) |

### 9.2 Changing the embedding model

* **Same dimension:** Set every active repository to `embedding_status = 'backfilling'` and enqueue `repo_backfill` per repository and `wiki_reembed` per installation. Rows are re-embedded in place; the HNSW indexes stay in use and need no rebuild (an optional `REINDEX CONCURRENTLY` afterwards can restore recall). Until a row is re-embedded, the `embedding_model` filter (§3) excludes it, so retrieval degrades to fewer or no neighbors instead of mixing models. Each agent reports `retrieval_skipped_reason` while its data is not ready.
* **Different dimension:** A schema migration. Drop the HNSW indexes, `ALTER` the vector columns to the new dimension with vectors set to `NULL`, run the backfill and re-embed jobs above, then recreate the indexes with `CREATE INDEX CONCURRENTLY`. Retrieval returns no neighbors during the migration; reviews still run.

---

## 10. Observability and Operator API

**Unauthenticated probes** (no tenant data): `GET /healthz` (process alive), `GET /readyz` (database reachable).

**Authenticated operator API** (`Bearer` token or mTLS; every call audited):

| Endpoint | Purpose |
|---|---|
| `GET /admin/status` | Per-installation queue depth by status, failed and skipped PRs, `rate_limit_reset_at`, `last_webhook_at`, spend vs. ceiling, embedding status per repo |
| `GET /admin/jobs?status=dead` | Inspect dead jobs; `POST /admin/jobs/{id}/retry` re-queues one |
| `POST /admin/reviews/rerun` | Force a review of a PR's current head (supersedes the existing review) |
| `PUT /admin/installations/{id}/settings` | Validated tenant overrides |
| `GET/POST/PATCH /admin/wiki/rules` | List, seed, deprecate or promote team rules ([Wiki Agent §5.3](./wiki-agent/spec.md#53-feedback-and-operator-governance)) |
| `GET /metrics` | Prometheus / OpenTelemetry metrics |

**Metrics:** webhook-to-review latency p50/p95; queue wait time by kind; per-agent stage duration (`code_agent_ms`, `wiki_agent_ms`, `review_agent_ms`); prompt-cache hit ratio (`cached_input_tokens / input_tokens`); token spend by agent, model and tenant; error rate by stage (`auth`, `git`, `prune`, `retrieval`, `llm`, `publish`); dead jobs; retrieval skips by reason. Task metrics *(draft)*: active sandboxes, run outcomes by reason, cost per task, gateway rejections. Tenant-level labels are limited to tier, not `installation_id`, to bound cardinality; per-tenant figures come from `/admin/status`.

**Per-job trace record** (metadata only, never code): `delivery_id`, `installation_id`, `repo_id`, `pr_number`, `head_sha`, `job_id`, `prompt_version`, prune stats, retrieval counts and skip reasons, token usage, cache hit rate, stage latencies, findings posted inline and in the body.

---

## 11. Evaluation and Promotion

Every agent has offline suites in `eval_cases` and records results in `eval_runs`; the suites and metrics are defined in each agent spec. Evals drive the same production code with the `CaptureSink` ([Review Agent §4.2](./review-agent/spec.md#42-capturesink-shadow-and-offline-eval)), never a reimplementation.

1. **Per-agent suites:** Code Agent (retrieval `recall@k`, prune and AST fidelity, anchor accuracy), Wiki Agent (rule `recall@k`, irrelevant-rule rate, consolidation), Review Agent (precision, recall, F1, FP rates, anchor validity, hallucination rate), Task Orchestrator *(draft)* (resolve rate, guardrails).
2. **End-to-end ablation:** The Review Agent runs every review suite in three modes: `review_only`, `review+code`, `review+code+wiki`.
3. **Reproducibility:** `temperature = 0` and pinned model snapshots. Each candidate runs every suite 3 times; the gate uses the **worst** run.
4. **Promotion gate:** A change to a prompt, rubric, model, `k` value, token budget or default prune patterns promotes only if, comparing against the runs marked `is_baseline`:
   * worst-run F1 ≥ baseline F1 − `eval.f1_tolerance` on each buggy suite;
   * severity-weighted FP rate ≤ `eval.max_fp_rate`;
   * `clean_fp_per_pr` and `hallucination_rate` do not increase;
   * ablation still shows each context layer earning its place: `review+code` F1 ≥ `review_only` F1 and `review+code+wiki` F1 ≥ `review+code` F1, each within `eval.f1_tolerance`;
   * a maintainer signs off. Promotion updates the production config pointer and marks the candidate's runs `is_baseline`.
5. **Online attribution:** `reviews.findings` and `reviews.cited_rule_ids` join with `finding_feedback` to give live precision per `prompt_version` and per wiki rule. A sustained drop alerts operators; rollback is a config change of `review.prompt_version`.
6. **Shadow mode (optional rollout step):** Opt-in tenants run a candidate config through the `CaptureSink` alongside production on live PRs (`reviews.is_shadow = true`), within their normal spend ceiling.
