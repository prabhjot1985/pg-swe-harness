-- 0001_initial.sql: platform schema from spec.md §3.
-- Task Orchestrator tables (tasks, task_runs) arrive with M2.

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
