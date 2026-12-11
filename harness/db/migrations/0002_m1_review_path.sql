-- 0002_m1_review_path.sql: storage the M1 review path needs beyond spec.md §3.

-- Wiki Agent (wiki-agent/spec.md §5.2-5.3): a learned repo rule that contradicts an
-- org rule is not applied; it is recorded here for operators to resolve.
CREATE TABLE agent_wiki_candidates (
    id BIGSERIAL PRIMARY KEY,
    installation_id BIGINT NOT NULL REFERENCES installations(id) ON DELETE CASCADE,
    repo_id BIGINT REFERENCES repositories(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('conflict')),
    org_rule_id BIGINT NOT NULL REFERENCES agent_wiki_knowledge(id) ON DELETE CASCADE,
    topic_category VARCHAR(100) NOT NULL,
    rule_description TEXT NOT NULL CHECK (char_length(rule_description) <= 280),
    source_pr_number INT,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    closed_at TIMESTAMPTZ
);
CREATE INDEX agent_wiki_candidates_open_idx
    ON agent_wiki_candidates (installation_id, status);

-- Review Agent (review-agent/spec.md §4): the check run published per reviewed head,
-- so a retried job updates the same run instead of creating another.
ALTER TABLE pull_requests ADD COLUMN check_run_id BIGINT;
ALTER TABLE pull_requests ADD COLUMN check_run_sha TEXT;
