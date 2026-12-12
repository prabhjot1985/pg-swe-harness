-- 0005_m3_portal.sql: Tenant Portal sessions, encrypted BYOK secrets, live run events,
-- and thinking-token / phase / log telemetry on task_runs.

CREATE TABLE portal_sessions (
    id BIGSERIAL PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,
    auth_kind TEXT NOT NULL CHECK (auth_kind IN ('github', 'operator')),
    github_user_id BIGINT,
    github_login TEXT NOT NULL,
    avatar_url TEXT,
    is_operator BOOLEAN NOT NULL DEFAULT false,
    installation_ids BIGINT[] NOT NULL DEFAULT '{}',
    github_token_enc BYTEA,
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX portal_sessions_expires_idx ON portal_sessions (expires_at);

CREATE TABLE installation_secrets (
    installation_id BIGINT NOT NULL REFERENCES installations(id) ON DELETE CASCADE,
    provider TEXT NOT NULL CHECK (provider IN ('anthropic', 'gemini', 'openai')),
    key_ciphertext BYTEA NOT NULL,
    key_hint TEXT NOT NULL,
    updated_by TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (installation_id, provider)
);

CREATE TABLE task_run_events (
    id BIGSERIAL PRIMARY KEY,
    installation_id BIGINT NOT NULL REFERENCES installations(id) ON DELETE CASCADE,
    task_id BIGINT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    run_id BIGINT NOT NULL REFERENCES task_runs(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN
        ('status', 'step', 'heartbeat', 'log', 'usage', 'verification', 'guardrails', 'error')),
    phase TEXT,
    message TEXT NOT NULL,
    meta JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX task_run_events_task_id_idx ON task_run_events (task_id, id);
CREATE INDEX task_run_events_run_id_idx ON task_run_events (run_id, id);

ALTER TABLE task_runs ADD COLUMN thinking_tokens BIGINT NOT NULL DEFAULT 0;
ALTER TABLE task_runs ADD COLUMN current_phase TEXT;
ALTER TABLE task_runs ADD COLUMN last_log_tail TEXT;
