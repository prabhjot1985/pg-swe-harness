-- 0007_m3_enterprise.sql: Persistent portal audit log and per-installation RBAC members.

CREATE TABLE audit_events (
    id BIGSERIAL PRIMARY KEY,
    installation_id BIGINT NOT NULL REFERENCES installations(id) ON DELETE CASCADE,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    method TEXT NOT NULL,
    path TEXT NOT NULL,
    request_id TEXT,
    meta JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX audit_events_inst_id_idx ON audit_events (installation_id, id DESC);
CREATE INDEX audit_events_inst_created_idx ON audit_events (installation_id, created_at DESC);

CREATE TABLE installation_members (
    installation_id BIGINT NOT NULL REFERENCES installations(id) ON DELETE CASCADE,
    github_login TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('viewer', 'labeller', 'admin')),
    added_by TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (installation_id, github_login)
);
CREATE INDEX installation_members_login_lower_idx
    ON installation_members (lower(github_login));
