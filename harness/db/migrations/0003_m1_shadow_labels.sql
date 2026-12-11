-- 0003_m1_shadow_labels.sql: operator verdicts on review findings, for the M1 shadow
-- week. Shadow reviews post nothing, so GitHub feedback (finding_feedback) never arrives
-- for them; an operator labels each finding instead, and the shadow report turns the
-- labels into precision per tenant before review.mode is set to 'live'.
--
-- reviews.findings[*] now also carries "body" (the comment text), so a shadow finding
-- can be judged without re-running the review. Older rows lack it.

CREATE TABLE finding_labels (
    id BIGSERIAL PRIMARY KEY,
    installation_id BIGINT NOT NULL REFERENCES installations(id) ON DELETE CASCADE,
    review_id BIGINT NOT NULL REFERENCES reviews(id) ON DELETE CASCADE,
    finding_id TEXT NOT NULL,
    verdict TEXT NOT NULL CHECK (verdict IN ('valid', 'invalid', 'nit')),
    note TEXT CHECK (char_length(note) <= 1000),
    labeled_by TEXT NOT NULL,
    labeled_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (review_id, finding_id)
);
CREATE INDEX finding_labels_install_idx ON finding_labels (installation_id, labeled_at);
