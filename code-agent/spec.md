# Agent Specification: Code Agent ("Structural & Codebase Memory")

> **Parent Platform Spec:** [Platform Spec](../spec.md)
> **Owned Table:** `agent_code_embeddings`
> **Triggered By:**
> * **Read path (in-worker fan-out during `review` job):** Produces `CodeContextPayload` JSON for the [PR Review Agent](../review-agent/spec.md).
> * **Write path (`code_memory_update`, `repo_backfill` jobs):** Updates `agent_code_embeddings` on PR merge or repo onboarding/model migration.

---

## 1. Purpose & Boundaries

The Code Agent isolates all **filesystem, git, AST, and structural vector memory** operations so the PR Review Agent never executes git commands or touches disk, and the Wiki Agent never parses source files.

* **Read path (Review Context):** Fetches PR diffs in a sandboxed ephemeral workspace, prunes noise, generates Tree-sitter AST structural summaries for oversized diffs, parses exact diff hunks for downstream line-anchor validation, and retrieves top-`k` semantically related files from `agent_code_embeddings`.
* **Write path (Code Memory):** Summarizes and embeds added/modified/renamed files on default-branch merges (`code_memory_update`) or initial repository onboarding (`repo_backfill`), and removes deleted files so stale code never leaks into reviews.

---

## 2. Owned Storage (`agent_code_embeddings`)

Defined in [Platform Spec §3](../spec.md#L173-L189):
* Scoped by `(installation_id, repo_id)` with `UNIQUE (repo_id, file_path)`.
* Stores `functional_summary`, `embedding_model`, `last_commit_sha`, `last_commit_at`, and `code_vector vector(1536)`.
* Indexed via `agent_code_embeddings_hnsw` (`vector_cosine_ops`). Every read query executes `SET LOCAL hnsw.iterative_scan = 'relaxed_order'` inside a read transaction.

---

## 3. Read Path Workflow (PR Review Context)

Runs concurrently with the Wiki Agent inside a claimed `review` job.

1. **Sandboxed Git Workspace Setup:**
   * Mint/fetch the cached 1-hour installation access token in memory (`installation_id`).
   * Create an isolated ephemeral temp directory per job; run shallow/blobless git fetch with:
     * `core.hooksPath=/dev/null`
     * `-c protocol.file.allow=never`
     * Symlink-escape path check on every touched file path.
   * Compute `merge_base_sha = git merge-base <base_sha> <head_sha>` (fetching `refs/pull/<pr_number>/head` if `head_sha` is unreachable from branch heads due to force-push).
   * Workspace directory is unconditionally removed in a `finally` block after `CodeContextPayload` is built.
2. **Diff Extraction & Pruning:**
   * Extract diff with `--no-ext-diff --unified=3`.
   * Drop paths matching effective `prune.patterns` (global defaults + `installations.settings` extensions: lockfiles, vendored/generated code, binary/image assets, pure-markdown edits).
   * Parse `diff_hunks` (`old_start`, `old_lines`, `new_start`, `new_lines`) for every surviving file so the PR Review Agent can validate GitHub inline line anchors deterministically without re-parsing git output.
   * If zero files survive pruning (or diff is delete-only with no code context needed), return `changed_files = []` so the Review Agent marks the PR `completed` without posting noise.
3. **Oversized File Handling & Token Budget:**
   * Files with diff > 8,000 tokens are downgraded from raw diff (`representation = 'diff'`) to an in-memory **Tree-sitter AST structural summary** (`representation = 'ast_summary'`, bounded parse timeout per file) capturing modified/top-level classes, functions, signatures, and imports.
   * Files lacking a bundled Tree-sitter grammar (e.g., giant SQL migrations, JSON, YAML) fall back to head/tail hunk truncation (`representation = 'truncated'`) or are moved to `overflow_files`.
   * Enforce `review.token_budget` (reserving fixed headroom for Wiki rules + rubric): drop excess files largest-first into `overflow_files`.
4. **Structural Vector Retrieval:**
   * Pre-check `repositories.embedding_model == cfg.embedding.model` and `repositories.embedding_status == 'ready'`. If false, skip retrieval cleanly (`code_neighbors = []`, `retrieval_skipped_reason = "model_mismatch" | "not_ready"`).
   * Build a compact retrieval query from `changed_files` paths, hunk headers (`@@ ... @@`), and extracted AST symbol identifiers (never raw full diffs, which dilute embedding signal).
   * Embed query with `embedding.model` (recording `embedding_tokens` for `installation_usage_monthly`) and query:
     ```sql
     SET LOCAL hnsw.iterative_scan = 'relaxed_order';
     SELECT file_path,
            functional_summary,
            1 - (code_vector <=> :query_vector) AS similarity
     FROM agent_code_embeddings
     WHERE installation_id = :installation_id
       AND repo_id = :repo_id
       AND code_vector IS NOT NULL
       AND embedding_model = :configured_model
       AND file_path <> ALL(:changed_file_paths)
     ORDER BY code_vector <=> :query_vector
     LIMIT :context_k;   -- default 3
     ```
   * Excluding `:changed_file_paths` ensures the `k` slots surface *related callers/callees/schemas* rather than redundant summaries of files already in the diff.

---

## 4. Output Contract (`CodeContextPayload` JSON)

Returned to the worker orchestrator and passed to the PR Review Agent:

```json
{
  "installation_id": 12345,
  "repo_id": 67890,
  "pr_number": 42,
  "head_sha": "abc123...",
  "merge_base_sha": "def456...",
  "prune_stats": {
    "files_in": 14,
    "files_dropped": 5,
    "ast_downgraded": 1,
    "tokens_saved": 18400
  },
  "changed_files": [
    {
      "file_path": "src/billing/ledger.py",
      "change_type": "modified",
      "representation": "diff",
      "content": "@@ -40,6 +40,12 @@ ...",
      "diff_hunks": [
        {"old_start": 40, "old_lines": 6, "new_start": 40, "new_lines": 12}
      ],
      "token_count": 310
    }
  ],
  "overflow_files": ["db/seed_dump.sql"],
  "code_neighbors": [
    {
      "file_path": "src/billing/models.py",
      "functional_summary": "Defines MonthlyUsage ledger and atomic upsert helpers...",
      "similarity": 0.86
    }
  ],
  "retrieval_skipped_reason": null,
  "token_usage": {
    "embedding_tokens": 145
  }
}
```

---

## 5. Write Path Workflows (`code_memory_update` & `repo_backfill`)

### 5.1 Incremental Merge Update (`code_memory_update`)
1. **Trigger:** Enqueued on `pull_request.closed` with `merged == true` (`is_fork` ignored; fork PRs never mutate `agent_code_embeddings`). Serialized per `repo_id` via `one_active_code_memory_per_repo`.
2. **File Set Isolation:** Compute added, modified, renamed, and deleted files across `base_sha..merge_commit_sha` (or GitHub `GET /pulls/{n}/files`) so both **squash merges** and **rebase merges** capture every changed file in the PR.
3. **Summarization & Throttling:** For each added/modified/new-rename file passing `prune.patterns`, generate a concise structural summary (responsibilities, public types/signatures, I/O & side effects) via `summary.model` (using Tree-sitter AST pre-extraction for large files). Process sequentially with rate-limit backoff and respect `installation_usage_monthly` spend limits.
4. **Monotonic Upsert & Cleanup:**
   * Upsert using `WHERE agent_code_embeddings.last_commit_at IS NULL OR agent_code_embeddings.last_commit_at <= EXCLUDED.last_commit_at` so delayed jobs never overwrite newer commits.
   * Delete removed paths and old paths of renames scoped by `(installation_id, repo_id, file_path)`.

### 5.2 Onboarding & Model Migration (`repo_backfill`)
1. **Onboarding:** Enqueued when `repositories` is added via `installation.created` / `installation_repositories.added`. Sets `embedding_status = 'backfilling'`, walks tracked files on `default_branch` (applying `prune.patterns`), summarizes/embeds in throttled chunks, and flips `embedding_status = 'ready'`.
2. **Model Migration:** When `embedding.model` changes cluster-wide, all active repos transition to `'backfilling'`, run `repo_backfill`, and drop/recreate `agent_code_embeddings_hnsw` once backfill completes.

---

## 6. Agent-Specific Guardrails & Evaluation

* **Budget & Latency:** Diff + prune + AST + retrieval phase budget `< 10s` p95; per-file Tree-sitter timeout `500ms`.
* **Offline Eval Suite (`agent = 'code'` in `eval_cases` / `eval_runs`):**
  * **Retrieval Suite:** Measures `recall@k` (must `relevant_files` appear in `code_neighbors`?) using fixture snapshots pinned at `fixture_ref` (pre-fix SHA to prevent post-fix leakage).
  * **AST & Prune Suite:** Verifies lockfiles/binaries are dropped, oversized diffs preserve modified symbol signatures in AST summaries, and `diff_hunks` match GitHub's diff line numbers 100%.
