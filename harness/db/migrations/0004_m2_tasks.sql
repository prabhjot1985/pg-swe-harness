-- 0004_m2_tasks.sql: Task Orchestrator storage (task-orchestrator/spec.md §2).
--
-- Beyond the spec's DDL, task_runs carries:
--   run_spec     what the sandbox needs to start (repo, SHAs, branch, prompt, instructions,
--                test commands); returned by POST /task-runs/{id}/started, never trusted back
--   start_sha    the commit the run started from: base_sha on the first iteration, the
--                agent branch head on later ones (push is fast-forward from it)
--   budget_usd   per-run spend limit the LLM gateway enforces
--   feedback     the iteration feedback this run was given (§9)

CREATE TABLE tasks (
    id BIGSERIAL PRIMARY KEY,
    installation_id BIGINT NOT NULL REFERENCES installations(id) ON DELETE CASCADE,
    repo_id BIGINT NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    source TEXT NOT NULL CHECK (source IN ('github_issue', 'github_project', 'pr_comment', 'jira')),
    source_key TEXT NOT NULL,           -- 'org/repo#123', project item node id, 'PROJ-456'
    source_url TEXT NOT NULL,
    source_number INT,                  -- issue or PR number for GitHub sources
    requested_by TEXT NOT NULL,         -- login of the human who triggered it
    title TEXT NOT NULL,
    spec JSONB NOT NULL,                -- normalized TaskSpec (§3.4); issue text is untrusted data
    status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN
        ('queued', 'running', 'awaiting_review', 'iterating',
         'pr_merged', 'pr_closed', 'failed', 'cancelled', 'budget_exhausted')),
    branch TEXT,                        -- 'agent/123-fix-ledger-rounding'
    pull_request_id BIGINT REFERENCES pull_requests(id) ON DELETE SET NULL,
    pr_number INT,                      -- known before the pull_requests row's webhook arrives
    iterations INT NOT NULL DEFAULT 0,  -- counted iterations (infrastructure retries excluded)
    extra_iterations INT NOT NULL DEFAULT 0, -- granted by a human /agent fix at the limit
    pending_feedback JSONB NOT NULL DEFAULT '[]'::jsonb, -- triggers received during a run (§9)
    spend_usd NUMERIC(12,6) NOT NULL DEFAULT 0,  -- running total over all runs
    project_item JSONB,                 -- {item_id, project_id, field_id, options} for Projects v2
    last_error TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (installation_id, source, source_key)
);
CREATE INDEX tasks_install_status_idx ON tasks (installation_id, status);
CREATE INDEX tasks_pull_request_idx ON tasks (pull_request_id) WHERE pull_request_id IS NOT NULL;
CREATE INDEX tasks_branch_idx ON tasks (repo_id, branch) WHERE branch IS NOT NULL;

CREATE TABLE task_runs (
    id BIGSERIAL PRIMARY KEY,
    installation_id BIGINT NOT NULL REFERENCES installations(id) ON DELETE CASCADE,
    task_id BIGINT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    iteration INT NOT NULL,             -- 0 = first attempt
    attempt INT NOT NULL DEFAULT 0,     -- infrastructure retries of the same iteration
    trigger TEXT NOT NULL CHECK (trigger IN
        ('intake', 'review_findings', 'ci_failure', 'pr_comment', 'branch_moved', 'retry')),
    runner TEXT NOT NULL,               -- 'claude-code' | 'codex' | 'openhands'
    runner_version TEXT NOT NULL,
    model TEXT NOT NULL,
    sandbox_provider TEXT NOT NULL,     -- 'fargate' | 'oci-container-instance' | 'docker'
    sandbox_ref TEXT,
    base_sha TEXT NOT NULL,             -- base branch commit the task targets
    start_sha TEXT NOT NULL,            -- commit the run started from
    status TEXT NOT NULL DEFAULT 'starting' CHECK (status IN
        ('starting', 'running', 'reporting', 'succeeded', 'failed',
         'timed_out', 'budget_exceeded', 'rejected', 'cancelled')),
    failure_reason TEXT,
    run_token_hash TEXT NOT NULL,       -- sha256 of the per-run callback/gateway token
    run_spec JSONB NOT NULL,
    feedback JSONB NOT NULL DEFAULT '[]'::jsonb,
    budget_usd NUMERIC(12,6) NOT NULL,
    deadline_at TIMESTAMPTZ NOT NULL,
    last_heartbeat_at TIMESTAMPTZ,
    patch BYTEA,                        -- git bundle of agent commits, <= task.max_patch_bytes
    result JSONB,                       -- TaskRunResult as reported by the sandbox (§7.3)
    verification JSONB,                 -- sandbox checks (advisory) + worker guardrail outcomes
    token_usage JSONB NOT NULL DEFAULT '{}'::jsonb, -- metered by the LLM gateway
    cost_usd NUMERIC(12,6) NOT NULL DEFAULT 0,
    log_excerpt TEXT,
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (task_id, iteration, attempt)
);
CREATE UNIQUE INDEX one_active_run_per_task
    ON task_runs (task_id)
    WHERE status IN ('starting', 'running', 'reporting');
CREATE INDEX task_runs_deadline_idx
    ON task_runs (deadline_at)
    WHERE status IN ('starting', 'running');
CREATE UNIQUE INDEX task_runs_token_idx ON task_runs (run_token_hash);
