# Agent Specification: PR Review Agent ("Synthesis, Reasoning & Publication")

> **Parent Platform Spec:** [Platform Spec](../spec.md)
> **Consumes:** `CodeContextPayload` ([Code Agent](../code-agent/spec.md)) + `WikiGuardrailsPayload` ([Wiki Agent](../wiki-agent/spec.md))
> **Owned Tables:** `reviews`, `finding_feedback`

---

## 1. Purpose & Boundaries

The PR Review Agent is the final decision and publication layer. It never runs `git`, never parses ASTs, and never queries vector indexes directly. Instead, it blends the structured JSON outputs of the **Code Agent** and **Wiki Agent**, executes a prompt-cached LLM review, validates every finding against exact diff hunks, and publishes through a swappable sink (`GitHubSink` or `CaptureSink`).

---

## 2. Inputs & Context Blending

1. **Short-Circuit Check:** If `CodeContextPayload.changed_files` is empty (everything pruned or delete-only with no findings warranted), mark `pull_requests.status = 'completed'`, `last_reviewed_sha = head_sha`, and exit without calling the LLM or posting to GitHub.
2. **Spend Gate:** Verify `installation_usage_monthly.spend_usd < effective_ceiling_usd` ([Platform Spec §5](../spec.md#L338)). If exceeded, skip LLM invocation and post at most one ceiling notice comment (`ceiling_notified_at IS NULL`).
3. **Cache-Optimized Prompt Layout:** Assemble messages in strict prefix-stability order to maximize provider prompt caching (Anthropic `cache_control` breakpoints / OpenAI cached prompt prefixes):
   1. **Block 1 — Static System Prefix (Cached across all tenants & PRs):** Versioned review rubric (`review.prompt_version`) covering **security**, **logic**, and **observability & operational readiness** (§2.1), severity definitions (`critical | high | medium | low`), and strict JSON output schema.
   2. **Block 2 — Org-Wide Wiki Rules (Cached across PRs within the same org):** `WikiGuardrailsPayload.org_rules`, sorted by `rule_id ASC`.
   3. **Block 3 — Repo Context (Cached across pushes to the same PR/repo):** `WikiGuardrailsPayload.repo_rules` (sorted by `rule_id ASC`) + `CodeContextPayload.code_neighbors` (sorted by `file_path ASC`).
   4. **Block 4 — User Message (Per-PR Dynamic Input):** `CodeContextPayload.changed_files` (`diff`, `ast_summary`, or `truncated`) + `overflow_files` manifest.

### 2.1 Observability & "Eye for the Unforeseen" Rubric (`category = 'observability'`)

Beyond security and logic correctness, the Review Agent checks whether new or modified code is **diagnosable in production when unexpected states happen**—while enforcing a strict anti-noise guardrail:

* **What to flag:**
  * **Silent / swallowed failures:** Empty `catch`/`except` blocks, ignored error returns, or broad fallbacks (`else` / `default`) that mask unexpected inputs or states without an error/warning log or failure counter.
  * **Unforeseen state transitions & invariants:** Unhandled enum/status variants, silent no-ops when a precondition fails, retry/timeout exhaustion, or partial batch failures that leave no metric or structured log trace.
  * **Critical I/O, async jobs & boundary mutations:** New external API calls, webhook handlers, background jobs, or billing/auth/state transitions missing outcome metrics (success/failure counts, latency) or correlation identifiers (e.g., `request_id`, `installation_id`, `job_id`).
  * **Unsafe logging:** Error logs that omit failure context (`err`/stack/stage) or, conversely, log raw secrets, tokens, PII, or full payloads.
* **Anti-noise guardrail (Precision rule):** Never request logs or metrics on pure utility functions, simple getters/mappers, or paths already covered by an enclosing framework/middleware error handler or metric wrapper visible in `CodeContextPayload.code_neighbors`.

---

## 3. Structured LLM Output & Anchor Validation

The LLM must return strict structured JSON (`temperature = 0` in eval, low temperature in prod) matching:

```json
{
  "summary": "Concise 2-3 sentence assessment of the PR.",
  "findings": [
    {
      "file": "src/billing/ledger.py",
      "line_start": 44,
      "line_end": 48,
      "side": "RIGHT",
      "category": "security | logic | observability",
      "severity": "high",
      "title": "Missing installation_id filter in tenant update",
      "body": "Updating ledger rows by repo_id alone violates tenant isolation...",
      "cited_rule_ids": [11],
      "code_snippet": "WHERE repo_id = :repo_id"
    }
  ]
}
```

### Pre-Publication Validation Pipeline
1. **Hallucination & Snippet Check:** Filter/flag findings whose `file` is absent from `CodeContextPayload.changed_files` or whose `code_snippet` does not appear in the provided diff/AST content (tracked via `hallucination_rate` in telemetry and evals).
2. **Diff-Hunk Anchor Validation:** Check every `(file, line_start, line_end, side)` against `CodeContextPayload.changed_files[*].diff_hunks` *before* calling GitHub:
   * GitHub's `POST /repos/{owner}/{repo}/pulls/{n}/reviews` fails the entire request (`422 Unprocessable Entity`) if even one inline comment targets a line outside a diff hunk.
   * Findings with valid hunk anchors and count ≤ `10` are queued as inline review comments (`anchor_valid = true, posted_inline = true`).
   * Findings with invalid anchors—or all findings when valid count > `10`—fall back cleanly into the consolidated review body (`posted_inline = false`).
3. **Stable Finding IDs:** Assign deterministic `finding_id = sha256(head_sha, file, line_start, title)[:16]` (or UUID) and embed `<!-- pg-swe-harness:finding_id=<id> -->` in each posted comment body so online feedback (§5) correlates unambiguously back to `reviews.findings`.

---

## 4. Publication Sinks & Fencing

### 4.1 `GitHubSink` (Production)
1. **Staleness & Fence Check (Pre-Publish):** Confirm `pull_requests.head_sha == CodeContextPayload.head_sha` and `pull_requests.status != 'closed'` before hitting the GitHub API so a superseded or closed PR never receives stale comments.
2. **Idempotent Supersession:** If an active `reviews` row already exists for `(pull_request_id, head_sha)` (e.g., manual re-run or retry after partial publish):
   * Minimize prior bot comments via GitHub GraphQL `minimizeComment` (`classifier: OUTDATED`).
   * Mark the prior `reviews` row `superseded = true`.
3. **Post Review & Persist:**
   * Call GitHub Pull Request Review API (`COMMENT` event — never `REQUEST_CHANGES` or `APPROVE` in v1). If GitHub still returns `422` on an inline anchor edge case, automatically retry once as a body-only summary review.
   * Capture returned `github_review_id` and per-comment `github_comment_id` into `findings`.
   * Inside a single Postgres transaction gated by `jobs.lock_token == :lock_token` and `pull_requests.head_sha == :head_sha`:
     * Insert into `reviews` (`is_shadow = false`, `cited_rule_ids` aggregated from findings).
     * Atomically increment `installation_usage_monthly` (combining token usage from Code Agent embeddings + Wiki Agent embeddings + Review Agent LLM tokens).
     * Update `pull_requests` (`status = 'completed'`, `last_reviewed_sha = head_sha`, `error = NULL`) and mark `jobs.status = 'done'`.

### 4.2 `CaptureSink` (Shadow Mode & Offline Eval)
* **Shadow mode (`is_shadow = true`):** Runs the exact same pipeline on live PRs for opt-in tenants without calling GitHub; writes findings (`github_review_id = NULL`) to `reviews` and records shadow spend in `installation_usage_monthly`.
* **Offline CLI eval (`eval run`):** Returns `ReviewResultPayload` directly to the eval harness, which writes metrics and `per_case` outcomes to `eval_runs` without touching `pull_requests` or `reviews`.

---

## 5. Online Feedback Loop (`finding_feedback`)

Feedback signals never trigger new reviews ([Platform Spec §5](../spec.md#L339)):
1. **Webhook Signals:** `pull_request_review_thread` (`resolved` → `'resolved'`) and `pull_request_review_comment` (`deleted` → `'deleted'`) parse `<!-- pg-swe-harness:finding_id=... -->` (or match `github_comment_id` in `reviews.findings`) and insert into `finding_feedback`.
2. **Reactions Poller:** Scheduled worker polls the GitHub Reactions API for active bot comments created within the last 14 days to capture `👍` (`thumbs_up`) and `👎` (`thumbs_down`).
3. **Attribution:**
   * Aggregates rolling precision proxy per `review.prompt_version` (triggering alerts + instant config rollback on degradation).
   * Feeds positive/negative signals on `reviews.cited_rule_ids` back to the [Wiki Agent](../wiki-agent/spec.md#L103-L107) to reinforce or deprecate tribal rules.

---

## 6. Evaluation & Promotion Gate (`agent = 'review'`)

* **Golden Suites (`eval_cases`):**
  * `security`, `logic` & `observability`:
    * `security` & `logic`: Built from **fix-reversal** cases (tracing bug-introducing commit `B` via `git blame` / `git log -S` on fix `F`, never `F^`, with Code/Wiki embeddings snapshotted at `fixture_ref` pre-fix) plus planted-bug fixtures.
    * `observability`: Planted-gap fixtures (swallowed exceptions, silent fallback branches, uninstrumented external I/O or async jobs, missing correlation IDs) plus well-instrumented negative fixtures to ensure the agent does not spam trivial logging nits.
  * `clean`: Negative PR fixtures (`expected_findings = []`) measuring false-positive rate directly.
* **Scoring Rules:**
  * **1-to-1 matching:** Findings match `expected_findings` 1-to-1 (greedy/bipartite on same `file`, overlapping line range, and matching `category`). Duplicate findings for the same bug count as `1 TP` + `(n - 1) FPs`.
  * **Metrics:** Precision, recall, F1 (on buggy suites), severity-weighted FP rate, `clean_fp_per_pr` (on `clean`), `anchor_validity`, `hallucination_rate`, prompt cache hit ratio, p50/p95 latency, and cost per review.
* **Promotion Gate (Worst-of-3):** Every prompt, rubric, model, or context-budget change runs 3x (`temperature = 0`) across all suites plus ablation (`Review-only` vs. `Review + Code` vs. `Review + Code + Wiki`), requiring worst-run F1 >= `baseline - eval.f1_tolerance` and severity-weighted FP rate <= `eval.max_fp_rate`.
