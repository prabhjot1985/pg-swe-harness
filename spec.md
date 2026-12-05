# pg-swe-harness — Platform Specification: Enterprise Multi-Tenant 3-Agent SWE & Review Harness

> **Agent Specifications:**
> * [Code Agent Spec](./code-agent/spec.md) — Sandboxed git diffing, pruning, Tree-sitter AST fallback, and `agent_code_embeddings` memory.
> * [Wiki Agent Spec](./wiki-agent/spec.md) — Tribal/organizational rule extraction, deduplication/lifecycle, and `agent_wiki_knowledge` lookup.
> * [PR Review Agent Spec](./review-agent/spec.md) — Context blending, prompt-cached LLM evaluation, diff-hunk anchor validation, and GitHub/Capture publishing.

---

## 1. Goal & Scope

* **Objective:** Build an enterprise-grade, multi-tenant, self-hosted 3-agent AI code review harness backed by a single consolidated database stack (PostgreSQL + `pgvector`).
* **Core Value:** Low-latency, codebase- and convention-aware security, logic, and observability reviews on incoming Pull Requests with strict tenant isolation, predictable cost controls, and independent per-agent evaluation gates.

**In scope (v1):**
* Multi-tenant GitHub App deployment (multiple org/user installations, plus configurable GitHub Enterprise Server `github_api_url`).
* Webhooks for `pull_request` (`opened`, `synchronize`, `reopened`, `closed`), `installation`, `installation_repositories`, and feedback-only events (`pull_request_review_thread`, `pull_request_review_comment`).
* Per-tenant configuration overrides, monthly spend ceilings, fair-share worker scheduling, and authenticated operator observability.

**Non-goals (v1):**
* Multi-provider VCS implementations (GitLab/Bitbucket — `provider` column reserved).
* Automated merge gating / required status checks beyond advisory PR review comments; conversational reply threads; RLHF/fine-tuning loops; web UI beyond authenticated operator diagnostics and health probes.

---

## 2. System Architecture & 3-Agent Orchestration

Asynchronous, event-driven, multi-tenant control plane. The FastAPI server only verifies signatures, enforces delivery idempotency, persists tenant/PR state, and enqueues jobs. All heavy work runs in stateless worker processes.

```
 [GitHub Webhooks (Multi-Tenant)]
        │  (HMAC-SHA256 verified, delivery-id deduped, <2s ack)
        ▼
 ┌──────────────┐       ┌──────────────────────────────────────────────────────┐
 │   FastAPI    │ ────> │               PostgreSQL + pgvector                  │
 │  Web Server  │       │  - Tenant state & RLS (installations, repos, PRs)    │
 └──────┬───────┘       │  - Code memory: agent_code_embeddings (vector 1536)  │
        │ (UPSERT job)  │  - Tribal memory: agent_wiki_knowledge (vector 1536) │
        ▼               │  - Durable queue, usage ledger, feedback, evals      │
 ┌──────────────┐       └──────────────────────────────────────────────────────┘
 │  Worker(s)   │             ▲ dedicated pool          ▲ dedicated pool
 │  1..n procs  │ ────────────┴─────────────────────────┘
 └──────┬───────┘   fair-share claim (FOR UPDATE SKIP LOCKED + per-tenant cap)
        │
        ├──► On PR Review (`review` job):
        │      ├── [1a. Code Agent] (async gather) ──► CodeContext JSON
        │      ├── [1b. Wiki Agent] (async gather) ──► WikiGuardrails JSON
        │      └── [2. PR Review Agent] (blends 1a + 1b) ──► GitHubSink / CaptureSink
        │
        └──► On PR Merge (`closed`, `merged = true`):
               ├── `code_memory_update` job ──► Code Agent updates `agent_code_embeddings`
               └── `wiki_memory_update` job ──► Wiki Agent updates `agent_wiki_knowledge`
```

**Why in-worker fan-out for reviews?**
Running `Code Agent` and `Wiki Agent` concurrently (`asyncio.gather`) inside a single claimed `review` job preserves the `<2s` webhook ack without adding cross-worker queue hop latency or orphaned partial-stage state. Meanwhile, background learning on merge runs as two decoupled jobs (`code_memory_update` and `wiki_memory_update`) so neither blocks PR reviews.

---

## 3. Shared Database Schema (PostgreSQL + `pgvector`)

All tenant-owned tables include `installation_id` to support mandatory query scoping, optional PostgreSQL Row-Level Security (`SET LOCAL app.current_installation_id`), and immediate offboarding via `ON DELETE CASCADE`.

```sql
CREATE EXTENSION IF NOT EXISTS vector;

-- Multi-tenant GitHub App installations
CREATE TABLE installations (
    id BIGINT PRIMARY KEY,              -- GitHub installation id
    account_login TEXT NOT NULL,
    account_type TEXT NOT NULL CHECK (account_type IN ('Organization', 'User')),
    github_api_url TEXT NOT NULL DEFAULT 'https://api.github.com',
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'suspended', 'deleted')),
    settings JSONB NOT NULL DEFAULT '{}'::jsonb, -- validated per-tenant overrides (§6)
    rate_limit_reset_at TIMESTAMPTZ,    -- shared cooldown on GitHub 403/429
    last_webhook_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ DEFAULT now(),
    created_at TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE repositories (
    id BIGINT PRIMARY KEY,              -- GitHub repository id (stable across renames)
    installation_id BIGINT NOT NULL REFERENCES installations(id) ON DELETE CASCADE,
    full_name TEXT NOT NULL,            -- 'org/repo'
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

-- One row per PR; head_sha is latest seen (mutable on synchronize)
CREATE TABLE pull_requests (
    id BIGSERIAL PRIMARY KEY,
    installation_id BIGINT NOT NULL REFERENCES installations(id) ON DELETE CASCADE,
    repo_id BIGINT NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    pr_number INT NOT NULL,
    status TEXT NOT NULL CHECK (status IN
        ('pending', 'processing', 'completed', 'failed', 'closed')),
    head_sha TEXT NOT NULL,
    base_sha TEXT NOT NULL,
    last_reviewed_sha TEXT,
    is_fork BOOLEAN NOT NULL DEFAULT false,
    error TEXT,
    updated_at TIMESTAMPTZ DEFAULT now(),
    created_at TIMESTAMPTZ DEFAULT now(),
    UNIQUE (repo_id, pr_number)
);
CREATE INDEX pull_requests_install_status_idx ON pull_requests (installation_id, status);

-- Owned by PR Review Agent: one row per live or shadow review run
CREATE TABLE reviews (
    id BIGSERIAL PRIMARY KEY,
    installation_id BIGINT NOT NULL REFERENCES installations(id) ON DELETE CASCADE,
    pull_request_id BIGINT NOT NULL REFERENCES pull_requests(id) ON DELETE CASCADE,
    head_sha TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    model TEXT NOT NULL,
    findings JSONB NOT NULL,            -- [{finding_id, file, line_start, line_end, category, severity, cited_rule_ids, github_comment_id}]
    cited_rule_ids BIGINT[] NOT NULL DEFAULT '{}', -- Wiki rule IDs referenced in this review
    github_review_id BIGINT,            -- null when sink=capture (shadow runs)
    is_shadow BOOLEAN NOT NULL DEFAULT false,
    superseded BOOLEAN NOT NULL DEFAULT false,
    token_usage JSONB,                  -- {input, cached_input, output, embedding}
    cost_usd NUMERIC(12,6),
    created_at TIMESTAMPTZ DEFAULT now()
);
CREATE UNIQUE INDEX reviews_active_live_idx
    ON reviews (pull_request_id, head_sha)
    WHERE is_shadow = false AND superseded = false;

-- Online feedback correlated to Review Agent findings & cited Wiki rules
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

-- Atomic monthly spend ledger shared across all 3 agents
CREATE TABLE installation_usage_monthly (
    installation_id BIGINT NOT NULL REFERENCES installations(id) ON DELETE CASCADE,
    month DATE NOT NULL,                -- UTC first day of month (YYYY-MM-01)
    input_tokens BIGINT NOT NULL DEFAULT 0,
    cached_input_tokens BIGINT NOT NULL DEFAULT 0,
    output_tokens BIGINT NOT NULL DEFAULT 0,
    embedding_tokens BIGINT NOT NULL DEFAULT 0,
    spend_usd NUMERIC(12,6) NOT NULL DEFAULT 0,
    ceiling_notified_at TIMESTAMPTZ,
    PRIMARY KEY (installation_id, month)
);

-- Layer 1 Memory (Owned by Code Agent): per-file structural embeddings
CREATE TABLE agent_code_embeddings (
    id BIGSERIAL PRIMARY KEY,
    installation_id BIGINT NOT NULL REFERENCES installations(id) ON DELETE CASCADE,
    repo_id BIGINT NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    file_path TEXT NOT NULL,
    functional_summary TEXT NOT NULL,
    embedding_model TEXT NOT NULL,
    last_commit_sha TEXT,
    last_commit_at TIMESTAMPTZ,
    code_vector vector(1536),
    updated_at TIMESTAMPTZ DEFAULT now(),
    UNIQUE (repo_id, file_path)
);
CREATE INDEX agent_code_embeddings_install_repo_idx
    ON agent_code_embeddings (installation_id, repo_id);
CREATE INDEX agent_code_embeddings_hnsw
    ON agent_code_embeddings USING hnsw (code_vector vector_cosine_ops);

-- Layer 2 Memory (Owned by Wiki Agent): org-wide & repo-scoped tribal rules
CREATE TABLE agent_wiki_knowledge (
    id BIGSERIAL PRIMARY KEY,
    installation_id BIGINT NOT NULL REFERENCES installations(id) ON DELETE CASCADE,
    repo_id BIGINT REFERENCES repositories(id) ON DELETE CASCADE, -- NULL = org-wide rule
    source_type TEXT NOT NULL CHECK (source_type IN ('merged_pr', 'review_feedback', 'manual_doc')),
    source_pr_number INT,
    topic_category VARCHAR(100) NOT NULL,
    rule_description TEXT NOT NULL,
    rule_hash TEXT NOT NULL,            -- normalized canonical hash for exact dedupe
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'superseded', 'deprecated')),
    superseded_by BIGINT REFERENCES agent_wiki_knowledge(id) ON DELETE SET NULL,
    reinforcement_count INT NOT NULL DEFAULT 1,
    confidence NUMERIC(4,3) NOT NULL DEFAULT 0.700,
    embedding_model TEXT NOT NULL,
    wiki_vector vector(1536),
    last_reinforced_at TIMESTAMPTZ DEFAULT now(),
    created_at TIMESTAMPTZ DEFAULT now()
);
CREATE INDEX agent_wiki_install_repo_status_idx
    ON agent_wiki_knowledge (installation_id, repo_id, status);
CREATE UNIQUE INDEX agent_wiki_active_hash_idx
    ON agent_wiki_knowledge (installation_id, COALESCE(repo_id, 0), rule_hash)
    WHERE status = 'active';
CREATE INDEX agent_wiki_knowledge_hnsw
    ON agent_wiki_knowledge USING hnsw (wiki_vector vector_cosine_ops);

-- Shared Durable Fair-Share Job Queue
CREATE TABLE jobs (
    id BIGSERIAL PRIMARY KEY,
    installation_id BIGINT NOT NULL REFERENCES installations(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN
        ('review', 'code_memory_update', 'wiki_memory_update', 'repo_backfill')),
    priority INT NOT NULL DEFAULT 0,    -- review (10) > code/wiki_memory_update (5) > repo_backfill (1)
    payload JSONB NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'running', 'done', 'dead')),
    attempts INT NOT NULL DEFAULT 0,
    max_attempts INT NOT NULL DEFAULT 3,
    run_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    locked_at TIMESTAMPTZ,
    locked_by TEXT,
    lock_token UUID,
    last_error TEXT,
    created_at TIMESTAMPTZ DEFAULT now()
);
CREATE INDEX jobs_dispatch ON jobs (priority DESC, run_at ASC) WHERE status = 'pending';
CREATE INDEX jobs_install_status_idx ON jobs (installation_id, status);

CREATE UNIQUE INDEX one_pending_review_per_pr
    ON jobs ((payload->>'repo_id'), (payload->>'pr_number'))
    WHERE kind = 'review' AND status = 'pending';

CREATE UNIQUE INDEX one_active_code_memory_per_repo
    ON jobs ((payload->>'repo_id'))
    WHERE kind IN ('code_memory_update', 'repo_backfill') AND status IN ('pending', 'running');

CREATE UNIQUE INDEX one_active_wiki_memory_per_repo
    ON jobs ((payload->>'repo_id'))
    WHERE kind = 'wiki_memory_update' AND status IN ('pending', 'running');

-- Shared Evaluation Harness Tables (§8)
CREATE TABLE eval_cases (
    id BIGSERIAL PRIMARY KEY,
    agent TEXT NOT NULL CHECK (agent IN ('code', 'wiki', 'review')),
    suite TEXT NOT NULL,
    name TEXT NOT NULL,
    fixture_ref TEXT NOT NULL,
    input_payload JSONB NOT NULL,
    expected_output JSONB NOT NULL,
    created_at TIMESTAMPTZ DEFAULT now(),
    UNIQUE (agent, suite, name)
);

CREATE TABLE eval_runs (
    id BIGSERIAL PRIMARY KEY,
    agent TEXT NOT NULL CHECK (agent IN ('code', 'wiki', 'review')),
    suite TEXT NOT NULL,
    config JSONB NOT NULL,
    metrics JSONB NOT NULL,
    per_case JSONB NOT NULL,
    created_at TIMESTAMPTZ DEFAULT now()
);
```

**Pgvector & Scaling Notes:**
* Workers must execute `SET LOCAL hnsw.iterative_scan = 'relaxed_order'` (`pgvector >= 0.8`) before querying `agent_code_embeddings` or `agent_wiki_knowledge` so `installation_id`/`repo_id` predicates never return fewer than `k` neighbors due to global HNSW top-`ef_search` filtering.
* At >10M rows, hash-partition `agent_code_embeddings` and `agent_wiki_knowledge` by `installation_id`.

---

## 4. Fair-Share Dispatch, Lifecycle & Error Handling

### 4.1 Tenant & Repo Lifecycle
* `installation.created` / `unsuspend`: upsert `installations` (`status = 'active'`) and `repositories`, enqueue `repo_backfill` (`priority = 1`).
* `installation.suspend`: mark `installations.status = 'suspended'`; workers skip suspended tenants.
* `installation.deleted` / `installation_repositories.removed`: delete row; `ON DELETE CASCADE` purges all tenant data and embeddings immediately.

### 4.2 Fair-Share Claim Query
Workers claim jobs using `FOR UPDATE OF j SKIP LOCKED` with per-installation concurrency caps and rate-limit cooldown checks:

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

### 4.3 Lease Recovery, Retries & Rate Limits
* **Fencing:** Every completion/failure update must assert `WHERE id = :job_id AND lock_token = :lock_token AND status = 'running'`.
* **Reaper:** Stale jobs (`status = 'running' AND locked_at < now() - interval '15 minutes'`) are checked against `one_pending_review_per_pr` / newer `head_sha` first; if superseded, mark `done`, else reset to `pending` (or `dead` if `attempts >= max_attempts`).
* **Backoff:** Standard failures back off `60s / 5m / 30m`. GitHub `403`/`429` rate limits set `installations.rate_limit_reset_at` and reschedule `run_at` without consuming `attempts`.
* **Dedupe & Cancellation:** `pull_request.closed` with `merged = false` marks `pull_requests.status = 'closed'` and deletes any `pending` `review` job. Rapid `synchronize` pushes overwrite the `pending` `review` job payload and reset `attempts = 0, run_at = now(), last_error = NULL`.

---

## 5. Multi-Tenancy, Security & Guardrails

* **Tenant & Pool Isolation:** Separate Postgres connection pools for Web API, Workers (`statement_timeout = 15s`), and Eval/Reporting. Optional RLS binds `app.current_installation_id` per transaction.
* **Data Residency & ZDR:** Source code and diffs only leave the perimeter to configured `review.model`, `summary.model`, and `embedding.model` endpoints (supporting regional/private deployments + Zero-Data-Retention headers). Logs never record diffs or webhook bodies.
* **Untrusted Code & Fork Policy:** Repository code is never executed (`core.hooksPath=/dev/null`, `protocol.file.allow=never`). External fork PRs are gated by `security.allow_fork_prs` (default `false`); even when enabled, fork PRs **never** trigger `code_memory_update` or `wiki_memory_update`.
* **Spend Ceiling:** Before claiming/running LLM work, workers verify `installation_usage_monthly.spend_usd < effective_ceiling_usd`. Once exceeded, reviews pause until the next UTC month and post a single notice comment (`ceiling_notified_at`).
* **Event-Loop Prevention:** Only `pull_request` (`opened`, `synchronize`, `reopened`) enqueues `review`. Feedback webhooks (`pull_request_review_thread`, `pull_request_review_comment`) and the periodic Reactions API poller write only to `finding_feedback`.

---

## 6. Configuration & Model Portability

| Setting | Default | Tenant Override | Notes |
|---|---|---|---|
| `embedding.model` | `text-embedding-3-small` | No (cluster-wide) | Tied to `vector(1536)` DDL |
| `embedding.dimension` | `1536` | No (cluster-wide) | Must match schema |
| `review.model` | deployment choice | Allowlisted | PR Review Agent LLM |
| `summary.model` | `gpt-4o-mini` | Allowlisted | Code & Wiki summarizer LLM |
| `code.context_k` | `3` | Yes (1–10) | Code neighbors per review |
| `wiki.org_rules_k` | `5` | Yes (0–15) | Org-wide Wiki rules per review |
| `wiki.repo_rules_k` | `5` | Yes (0–15) | Repo-scoped Wiki rules per review |
| `review.token_budget` | `60000` | Yes (capped) | Total input token cap |
| `prune.patterns` | lockfiles, vendors, binaries | Extendable | Glob patterns |
| `security.allow_fork_prs` | `false` | Yes | Fork PR review policy |
| `spend.ceiling_usd` | deployment default | Yes (<= max) | Monthly per-install cap |
| `queue.max_concurrent_per_install` | `3` | Tier-based | Fair-share worker limit |
| `review.prompt_version` | deployment-pinned | Optional | Stored in `reviews` |
| `eval.f1_tolerance` | `0.02` | No | Promotion gate (§8) |
| `eval.max_fp_rate` | `0.25` | No | Promotion gate (§8) |

**Model Portability:** Changing `embedding.model` sets `repositories.embedding_status = 'backfilling'`. While backfilling or mismatched, both Code Agent and Wiki Agent return empty vector context cleanly (`retrieval_skipped_reason` set) until `repo_backfill` and Wiki re-embedding complete and HNSW indexes are rebuilt.

---

## 7. Observability & Operator Endpoints

* **Unauthenticated Probes:** `GET /healthz` (process alive), `GET /readyz` (DB reachable) — zero tenant metadata exposed.
* **Authenticated Operator Endpoints (`Bearer` / mTLS):**
  * `GET /admin/status`: per-installation queue depths (`pending`, `running`, `dead`), `failed` PRs, `rate_limit_reset_at`, `last_webhook_at`, monthly spend vs. ceiling.
  * `GET /metrics`: Prometheus/OTel metrics for webhook-to-review p50/p95 latency, per-agent stage duration (`code_agent_ms`, `wiki_agent_ms`, `review_agent_ms`), LLM prompt cache hit ratio, token spend by agent & tenant, and failure rates.

---

## 8. Cross-Agent Evaluation & Promotion Gate

Each agent maintains its own suite in `eval_cases` / `eval_runs` (see individual agent specs for metrics), plus an end-to-end **ablation gate**:
1. **Unit-Agent Evals:** Code Agent (`recall@k`, AST fidelity) and Wiki Agent (`rule recall@k`, contradiction rate) are scored independently.
2. **End-to-End & Ablation Runs:** Review Agent executes 3x (`temperature = 0`) across `security`, `logic`, `observability`, and `clean` suites in three modes: `Review-only`, `Review + Code`, and `Review + Code + Wiki`.
3. **Promotion Gate:** Candidate changes promote only if worst-of-3 F1 >= `baseline - eval.f1_tolerance`, severity-weighted FP rate <= `eval.max_fp_rate`, and `clean_fp_per_pr` + `hallucination_rate` do not regress.
4. **Online Attribution:** `reviews.findings` + `reviews.cited_rule_ids` join with `finding_feedback` to track live precision per `prompt_version` and per Wiki rule.
