# Agent Specification: Code Agent (Structural and Codebase Memory)

> **Parent spec:** [Platform](../spec.md)
> **Owned table:** `agent_code_embeddings` ([Platform §3](../spec.md#3-database-schema))
> **Runs in:**
> * **Review read path:** inside a `review` job, concurrently with the Wiki Agent. Produces `CodeContextPayload` for the [PR Review Agent](../review-agent/spec.md).
> * **Task read path** *(Task Orchestrator, draft)*: inside a `task_start` job. Produces `CodeContextPayload` with neighbors only.
> * **Write path:** `code_memory_update` (merge into the default branch) and `repo_backfill` (onboarding, default-branch change, embedding-model change).

---

## 1. Purpose and Boundaries

The Code Agent owns every **filesystem, git, AST and code-vector** operation, so the PR Review Agent never runs git or touches disk and the Wiki Agent never parses source files.

* **Review read path:** fetch the PR into an isolated scratch workspace, prune noise, summarize oversized files with Tree-sitter, parse exact diff hunks for anchor validation, and retrieve the top `k` related files from memory.
* **Task read path:** retrieve related files for an issue description, with no diff.
* **Write path:** keep `agent_code_embeddings` an accurate picture of the **default branch**: summarize and embed added, modified and renamed files, and delete removed ones so stale code never reaches a prompt.

The Code Agent never executes repository code. Its workspace is a scratch directory, not a sandbox; code execution happens only in [Task Orchestrator](../task-orchestrator/spec.md) sandboxes.

---

## 2. Owned Storage

`agent_code_embeddings` holds one row per file of the default branch:
* scoped by `(installation_id, repo_id)` with `UNIQUE (repo_id, file_path)`;
* `functional_summary`, `embedding_model`, `last_commit_sha`, `last_commit_at`, `code_vector`;
* queried through the `agent_code_embeddings_hnsw` cosine index, always with `SET LOCAL hnsw.iterative_scan = 'relaxed_order'` and an `embedding_model` filter ([Platform §3](../spec.md#3-database-schema)).

Only the write path changes rows. Files from unmerged PRs are never stored.

---

## 3. Read Path (Review Context)

Inputs from the review job: the claimed job (`installation_id`, `repo_id`, `pr_number`, `head_sha`, `base_sha`) and the PR's changed-file list ([Platform §6](../spec.md#6-review-job-flow)).

### 3.1 Workspace

1. Get the installation token from the in-memory cache ([Platform §7](../spec.md#7-security-and-tenancy)).
2. Create a fresh temporary directory for this job. Fetch with a partial clone (`--filter=blob:none`) and these settings:
   * `core.hooksPath=/dev/null`
   * `-c protocol.file.allow=never`
   * reject any path that resolves outside the workspace (symlink escape check) before reading it.
3. Fetch `head_sha` and `base_sha`. If `head_sha` is not reachable from a branch (for example after a force-push), fetch `refs/pull/<pr_number>/head`.
4. Compute `merge_base_sha = git merge-base <base_sha> <head_sha>`.
5. Remove the workspace in a `finally` block once the payload is built, on success or failure.

### 3.2 Diff extraction and pruning

1. `git diff --no-ext-diff --no-textconv --unified=3 -M <merge_base_sha> <head_sha>`.
2. Drop paths matching the effective `prune.patterns` (defaults plus tenant extensions): lockfiles, vendored and generated code, binaries and images, and changes that touch only Markdown.
3. For every surviving file, parse `diff_hunks` (`old_start`, `old_lines`, `new_start`, `new_lines`). The Review Agent validates comment anchors against these, so they must match GitHub's line numbering exactly, for both sides (`RIGHT` = new lines, `LEFT` = removed lines).
4. Whole-file deletions are listed with `change_type = 'deleted'` and no content. Lines removed inside a file that still exists are part of a normal diff and are always reviewed (removing an auth check is a change worth reviewing).
5. If no file survives pruning, or every surviving change is a whole-file deletion, return `changed_files = []`. The Review Agent then completes the PR without posting.

### 3.3 Oversized files and the token budget

Token counts use the review model's tokenizer, or 4 characters per token when it is unavailable.

1. A file whose diff exceeds `code.ast_threshold_tokens` (8,000) is replaced by a **Tree-sitter structural summary** (`representation = 'ast_summary'`): the classes, functions and signatures that the diff touches, plus top-level declarations and imports. The parse has a 500 ms timeout per file. `diff_hunks` are still provided so findings can be anchored.
2. A file with no bundled grammar (for example large SQL, JSON or YAML) or whose parse times out keeps its first and last hunks up to the threshold (`representation = 'truncated'`).
3. The diff budget is `review.token_budget` minus a fixed reserve for the rubric, `wiki.max_context_tokens`, and the code neighbors. If the files still exceed it, move whole files to `overflow_files`, largest first (ties broken by path), until it fits. The Review Agent lists overflow files as "not reviewed".

### 3.4 Neighbor retrieval

1. If `repositories.embedding_status = 'pending'` (first backfill not finished), return `code_neighbors = []` with `retrieval_skipped_reason = 'not_ready'`. If it is `'backfilling'` (re-embedding after a model or branch change), run the query anyway; the `embedding_model` filter returns only rows already re-embedded, and `retrieval_skipped_reason = 'partial_migration'`.
2. Build a short query from the changed paths, the hunk headers (`@@ … @@` context lines), and the symbol names from the diff or AST summaries. Do not embed raw diffs; they dilute the signal.
3. Embed the query with `embedding.model`; usage is metered as it happens ([Platform §8.1](../spec.md#81-metering)). Then:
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
   LIMIT :context_k;   -- code.context_k, default 3
   ```
4. Files already in the diff are excluded so the `k` slots go to related callers, callees and schemas instead of repeating the diff.

---

## 3A. Read Path (Task Context) *(Task Orchestrator, draft)*

Used by the [Task Orchestrator §4](../task-orchestrator/spec.md#4-context-assembly). There is no diff and no workspace.

1. Build the query from the issue title, acceptance criteria and `linked_files_hint`.
2. Run the §3.4 query with `LIMIT task.code_context_k` (default 8) and without the changed-file exclusion. Files named in `linked_files_hint` that exist in memory are always included, ahead of similarity results.
3. Return a `CodeContextPayload` with `changed_files = []`, `overflow_files = []` and `code_neighbors` filled.

---

## 4. Output Contract (`CodeContextPayload`)

```json
{
  "installation_id": 12345,
  "repo_id": 67890,
  "pr_number": 42,
  "head_sha": "abc123...",
  "merge_base_sha": "def456...",
  "prune_stats": {
    "files_in": 14,
    "files_pruned": 5,
    "ast_summarized": 1,
    "truncated": 0,
    "overflowed": 1,
    "tokens_saved": 18400
  },
  "changed_files": [
    {
      "file_path": "src/billing/ledger.py",
      "previous_path": null,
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
  "token_usage": {"embedding_tokens": 145}
}
```

| Field | Values |
|---|---|
| `change_type` | `added`, `modified`, `renamed`, `deleted` |
| `representation` | `diff`, `ast_summary`, `truncated`, `none` (deleted files) |
| `retrieval_skipped_reason` | `null`, `not_ready`, `partial_migration` |
| `pr_number`, `head_sha`, `merge_base_sha` | `null` in task mode |

`code_neighbors` is sorted by `file_path` before it is returned, so the Review Agent's prompt is deterministic.

---

## 5. Write Path

### 5.1 Merge update (`code_memory_update`)

1. **Trigger:** `pull_request.closed` with `merged = true` and `base_ref == default_branch` ([Platform §4.3](../spec.md#43-pull-request-events)). Fork PRs are included: once merged, their code is part of the default branch. Merges that arrive while a job is pending are coalesced into `payload.merges[]` ([Platform §5.2](../spec.md#52-serialization-and-coalescing)).
2. **File set:** For each merge, list added, modified, renamed and deleted files with `GET /pulls/{n}/files` (complete for squash, rebase and merge commits alike). If the PR has more files than the API returns (3,000), enqueue `repo_backfill` instead.
3. **Read file content at the merge commit** (`merge_commit_sha`), not at the PR head, so the stored summary matches the default branch.
4. **Summarize:** For each added, modified or renamed file that passes `prune.patterns`, ask `summary.model` for a short structural summary: responsibilities, public types and signatures, inputs, outputs and side effects. Large files are summarized from their Tree-sitter outline. Process files one at a time with rate-limit backoff; check the spend ceiling before each call and heartbeat the job.
5. **Upsert monotonically**, so a delayed job never overwrites a newer commit:
   ```sql
   INSERT INTO agent_code_embeddings (
       installation_id, repo_id, file_path, functional_summary,
       embedding_model, last_commit_sha, last_commit_at, code_vector
   ) VALUES (
       :installation_id, :repo_id, :file_path, :summary,
       :embedding_model, :commit_sha, :commit_at, :vector
   )
   ON CONFLICT (repo_id, file_path) DO UPDATE
   SET functional_summary = EXCLUDED.functional_summary,
       embedding_model    = EXCLUDED.embedding_model,
       last_commit_sha    = EXCLUDED.last_commit_sha,
       last_commit_at     = EXCLUDED.last_commit_at,
       code_vector        = EXCLUDED.code_vector,
       updated_at         = now()
   WHERE agent_code_embeddings.last_commit_at IS NULL
      OR agent_code_embeddings.last_commit_at <= EXCLUDED.last_commit_at;
   ```
6. **Delete** removed files and the old path of renamed files, scoped by `(installation_id, repo_id, file_path)` and only where `last_commit_at <= :commit_at`.

### 5.2 Backfill (`repo_backfill`)

Runs on onboarding, on a default-branch change, and on an embedding-model change ([Platform §9.2](../spec.md#92-changing-the-embedding-model)).

1. Set `embedding_status = 'backfilling'`.
2. List tracked files on the current head of `default_branch`, apply `prune.patterns`, and order by most recent commit. Take at most `code.backfill_max_files`.
3. Summarize and embed in chunks of 50 files, using the §5.1 upsert. After each chunk, save the last processed path in `payload.cursor` (fenced) so a retried job resumes there.
4. Delete rows for paths that no longer exist on the branch.
5. Set `embedding_model = embedding.model` and `embedding_status = 'ready'`.

Backfill does not drop or rebuild the HNSW index; other repositories keep using it ([Platform §9.2](../spec.md#92-changing-the-embedding-model)).

---

## 6. Guardrails and Evaluation

* **Latency:** The review read path (workspace, diff, prune, AST, retrieval) must finish within 10 s at p95 and is cut off at 60 s. Tree-sitter has a 500 ms timeout per file.
* **Workspace limits:** Per-job disk quota (default 2 GiB); fetch aborts beyond it and the job fails with `error = 'repo_too_large'`.
* **Offline evals** (`agent = 'code'`):
  * **Retrieval suite:** `recall@k` of the files listed in `expected_output.relevant_files`, run against an embedding snapshot built at `fixture_ref` (the pre-fix commit, so the fix cannot leak into retrieval).
  * **Prune and AST suite:** lockfiles and binaries are dropped; AST summaries keep every modified symbol's signature; `diff_hunks` match GitHub's hunk numbering for 100% of files.
  * **Write-path suite:** a sequence of merges (including out-of-order delivery, renames and deletes) ends with memory equal to the expected file set.
