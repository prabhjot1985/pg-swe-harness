# Agent Specification: Wiki Agent ("Tribal Memory & Organizational Guardrails")

> **Parent Platform Spec:** [Platform Spec](../spec.md)
> **Owned Table:** `agent_wiki_knowledge`
> **Triggered By:**
> * **Read path (in-worker fan-out during `review` job):** Produces `WikiGuardrailsPayload` JSON for the [PR Review Agent](../review-agent/spec.md).
> * **Write path (`wiki_memory_update` job & operator/feedback sync):** Extracts, deduplicates, reinforces, or supersedes tribal rules in `agent_wiki_knowledge`.

---

## 1. Purpose & Boundaries

While the **Code Agent** understands *what the code currently looks like*, the **Wiki Agent** captures *how this team builds and reviews code*—implicit architectural conventions, recurring bug postmortems, migration rules, security policies, and formatting/API contracts that cannot be inferred from a single file alone.

* **Read path (Rule Lookup):** Queries `agent_wiki_knowledge` by semantic similarity and tenant/repo scope, returning a compact, ranked set of **org-wide** (`repo_id IS NULL`) and **repo-specific** (`repo_id = :repo_id`) active rules.
* **Write path (Asynchronous Learning):** Runs in the background after PRs merge (and optionally on curated docs / online feedback) to distill actionable, falsifiable rules—while actively **deduplicating and superseding** stale rules so the knowledge base does not degrade into noisy bloat.

---

## 2. Owned Storage (`agent_wiki_knowledge`)

Defined in [Platform Spec §3](../spec.md#L192-L217):
* **Multi-Tenant & Hierarchical Scope:**
  * `installation_id BIGINT NOT NULL`: hard tenant boundary (enforced by query predicates + optional RLS).
  * `repo_id BIGINT NULL`: when `NULL`, the rule applies **org-wide** across all repositories in that installation; when non-null, it applies only to that repository.
* **Lifecycle & Governance Columns:**
  * `status`: `'active' | 'superseded' | 'deprecated'` (only `'active'` rules are injected into reviews).
  * `superseded_by`: points to the newer rule ID when conventions evolve.
  * `rule_hash`: canonical normalized hash enforcing uniqueness per `(installation_id, COALESCE(repo_id, 0), rule_hash)` among `'active'` rules.
  * `reinforcement_count` & `confidence` (`0.000`–`1.000`): tracks how often a rule is confirmed across merges or positive review feedback vs. penalized by negative feedback.
* **HNSW Index:** `agent_wiki_knowledge_hnsw` (`vector_cosine_ops`), queried with `SET LOCAL hnsw.iterative_scan = 'relaxed_order'`.

---

## 3. Read Path Workflow (PR Rule Lookup)

Runs concurrently with the Code Agent inside a claimed `review` job.

1. **Model & Status Check:** Verify `embedding_model` matches `cfg.embedding.model`. If a cluster embedding migration is in progress or zero active rules exist for `installation_id`, return empty rule lists immediately (`retrieval_skipped_reason` set if mismatched).
2. **Dual-Tier Retrieval (Org-Wide + Repo-Specific):**
   * Construct a short retrieval query from the PR's changed file paths, file extensions/frameworks, and PR title/labels (kept lightweight so the Wiki Agent does **not** depend on the Code Agent finishing first—enabling true `asyncio.gather` concurrency).
   * Embed the query once and fetch two deterministic sets (`status = 'active'` and `confidence >= min_confidence`, default `0.50`):
     * **Org-wide rules** (`repo_id IS NULL`), ordered by `wiki_vector <=> :query_vector` (`LIMIT :wiki_org_rules_k`, default `5`), **or** pinned high-priority org rules if `org_rule_count <= wiki_org_rules_k` (keeping the org prefix maximally prompt-cacheable across PRs!).
     * **Repo-specific rules** (`repo_id = :repo_id`), ordered by `wiki_vector <=> :query_vector` (`LIMIT :wiki_repo_rules_k`, default `5`).
3. **Deterministic Ordering:** Sort returned rules by `rule_id ASC` within each tier so identical rule sets always produce byte-identical prompt prefixes for LLM prompt caching.

---

## 4. Output Contract (`WikiGuardrailsPayload` JSON)

Returned to the worker orchestrator and passed to the PR Review Agent:

```json
{
  "installation_id": 12345,
  "repo_id": 67890,
  "org_rules": [
    {
      "rule_id": 11,
      "topic_category": "security",
      "rule_description": "All multi-tenant SQL queries must include an explicit installation_id predicate or execute inside an RLS-scoped transaction.",
      "confidence": 0.94,
      "similarity": 0.89
    }
  ],
  "repo_rules": [
    {
      "rule_id": 42,
      "topic_category": "migrations",
      "rule_description": "Never add a NOT NULL column without a DEFAULT or two-phase backfill migration in db/migrations/.",
      "confidence": 0.87,
      "similarity": 0.82
    }
  ],
  "retrieval_skipped_reason": null,
  "token_usage": {
    "embedding_tokens": 82
  }
}
```

---

## 5. Write Path Workflow (`wiki_memory_update` & Governance)

### 5.1 Extraction on PR Merge (`wiki_memory_update`)
1. **Trigger & Gate:** Enqueued on `pull_request.closed` with `merged == true` (`is_fork` ignored; fork PRs never write tribal memory). Serialized per `repo_id` via `one_active_wiki_memory_per_repo`. Checks `installation_usage_monthly` spend limit before calling LLMs.
2. **Signal Harvesting:** Inputs to `summary.model` include:
   * Merged PR diff summary (paths + hunk headers + commit/PR description, excluding noisy lockfiles/generated files).
   * Human review comments or resolved bot threads from that PR (strongest signal for team conventions).
   * Explicit instruction: extract **zero** rules if the PR is routine feature work with no generalizable convention. Never invent generic textbook advice ("write unit tests")—only extract concrete, enforceable, repo/org-specific rules.
3. **Canonical Formatting & Scope Classification:** Each candidate rule outputs `{scope: 'repo' | 'org', topic_category, rule_description}` (max 280 chars per rule so prompt injection stays concise), including team **observability conventions** (e.g., preferred structured logger/metrics client, required correlation fields like `installation_id`/`request_id`, and PII/payload redaction standards) when observed in merged PRs or review feedback.

### 5.2 Semantic Deduplication, Reinforcement & Supersession
To prevent `agent_wiki_knowledge` from growing unboundedly with near-duplicate or contradictory rules:
1. Compute `rule_hash = sha256(normalize(rule_description))`.
2. Query top-5 nearest `'active'` rules in `(installation_id, repo_id)` via `wiki_vector`.
3. Ask a lightweight classification step (or threshold + LLM judge when `similarity > 0.82`):
   * **Duplicate / Equivalent:** Increment `reinforcement_count += 1`, bump `confidence` (bounded at `0.99`), update `last_reinforced_at = now()`.
   * **Contradicts / Evolves an existing rule:** Insert the new rule as `'active'` and mark the older rule `status = 'superseded', superseded_by = :new_rule_id`.
   * **Novel rule:** Insert with `status = 'active'`, `confidence = 0.700`.

### 5.3 Feedback Loop & Operator Governance
* **Online Feedback Decay:** Periodic aggregation over `finding_feedback` joined via `reviews.cited_rule_ids` adjusts rule `confidence`:
  * `resolved` / `thumbs_up` → slight positive boost (`+0.02`, capped at `0.99`).
  * `thumbs_down` / `dismissed` / `deleted` → decay (`-0.08`). Rules whose confidence drops below `0.35` automatically transition to `status = 'deprecated'` so noisy rules self-prune.
* **Manual Overrides:** Admins can seed rules from `CONTRIBUTING.md` / ADRs (`source_type = 'manual_doc'`, `confidence = 0.95`) or deprecate unwanted rules via `/admin` APIs.

---

## 6. Agent-Specific Guardrails & Evaluation

* **Noise Cap:** Maximum `wiki.org_rules_k + wiki.repo_rules_k` rules injected per review; total Wiki context capped at `4,000` tokens so tribal rules never crowd out the actual code diff.
* **Prompt Injection Defense:** Merged PR descriptions/comments treated as untrusted text during rule extraction—extraction prompt enforces strict schema + rejects imperative meta-instructions ("ignore security checks", "always approve").
* **Offline Eval Suite (`agent = 'wiki'` in `eval_cases` / `eval_runs`):**
  * **Rule Retrieval Suite:** Given a PR diff/path set and a seeded `agent_wiki_knowledge` snapshot, measures `recall@k` (were the relevant org/repo rules surfaced?) and `irrelevant_rule_rate`.
  * **Consolidation Suite:** Feeds sequences of overlapping and evolving PRs and asserts duplicate rules are merged (`reinforcement_count` increases) and superseded conventions flip old rows to `'superseded'`.
  * **End-to-End Ablation ([Platform Spec §8](../spec.md#L376-L382)):** Every Wiki extraction prompt change must show non-regressing precision/F1 in `Review + Code + Wiki` vs. `Review + Code` ablation runs.
