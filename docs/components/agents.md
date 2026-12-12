# Review & Memory Agents (`code`, `wiki`, `review`)

Three cooperating non-executing agents produce codebase-aware, convention-aware PR reviews and learn continuously from merged PRs and developer feedback. Contracts live in [harness/agents/contracts.py](../../harness/agents/contracts.py).

## Data flow

```
                handle_review (worker)
               ┌─────────┴──────────┐
               ▼                    ▼
         [Code Agent]         [Wiki Agent]
     scratch clone (no hooks)  agent_wiki_knowledge
     prune + Tree-sitter AST   org + repo rule lookup
     agent_code_embeddings          │
               │                    │
     CodeContextPayload    WikiGuardrailsPayload
               └─────────┬──────────┘
                         ▼
                 [PR Review Agent]
       cache-stable prompt -> JSON schema output
       snippet + diff-hunk anchor validation
                         │
          ┌──────────────┴──────────────┐
          ▼ (live)                      ▼ (shadow)
     GitHubSink                   CaptureSink
  (COMMENT review +          (is_shadow = true row,
   harness/review check)      no GitHub calls)
```

## Code Agent (`harness/agents/code/`)

- **Role:** Builds PR diff context (`CodeContextPayload`) without executing repository code, and maintains per-file semantic summaries + 1536-dim vectors of each repo's `default_branch` in `agent_code_embeddings`.
- **Read path (`agent.py:review_context`):**
  1. Opens an isolated scratch `Workspace` (`workspace.py`) with `core.hooksPath=/dev/null`, `protocol.file.allow=never`, symlink-escape checks, and disk quota enforcement (`code_workspace_quota_bytes`).
  2. Parses `git diff` (`diff.py`), removes pruned paths (`DEFAULT_PRUNE_PATTERNS` + tenant extensions), and for files exceeding `code_ast_threshold_tokens` (`8000`), generates a structural Tree-sitter AST summary (`ast_summary.py`) covering changed symbols, or falls back to head/tail hunk truncation.
  3. Fits changed files into `review.token_budget - RUBRIC_RESERVE_TOKENS - neighbor_budget`, spilling largest files first into `overflow_files`.
  4. When `repositories.embedding_status == 'ready'`, embeds `file paths + symbols + hunk headers` and runs `hnsw.iterative_scan = 'relaxed_order'` against `agent_code_embeddings` filtered by `installation_id`, `repo_id`, and `embedding_model`.
- **Write path (`apply_merge`, `backfill`):**
  - `apply_merge` updates embeddings for changed/added files and deletes removed paths. If a merge hits `>= MAX_PR_FILES` or renames, it schedules `repo_backfill`.
  - `backfill` checkpoints progress (`cursor`) every `code_backfill_chunk` (`50`) files up to `code.backfill_max_files` (`5000`), prioritizing recently committed files.

## Wiki Agent (`harness/agents/wiki/agent.py`)

- **Role:** Extracts, deduplicates, evolves, and retrieves team conventions in `agent_wiki_knowledge` (`org_rules` with `repo_id IS NULL`, plus `repo_rules`). Never executes git or reads source files.
- **Read path (`guardrails`):** Builds a query from PR title, labels, file extensions/framework hints, and paths; fetches up to `wiki.org_rules_k` and `wiki.repo_rules_k` rules above `wiki.min_confidence` (`0.50`) and trims weakest rules first to stay within `wiki.max_context_tokens` (`4000`).
- **Write path (`extract`, `consolidate`, `aggregate_feedback`):**
  - `extract` prompts `summary_model` with PR title/paths/hunk headers and review comments from write-access humans (fork PR bodies and agent-authored PR bodies are excluded to block prompt injection), validating length `<= 280` chars and filtering trivial/directive rules.
  - `consolidate` checks vector similarity (`> 0.92` → reinforce existing rule; `0.82–0.92` → LLM classify as `duplicate` / `evolves` / `novel`). Evolved repo rules supersede the old rule; evolved org rules are held in `agent_wiki_candidates` for operator review.
  - `aggregate_feedback` adjusts rule confidence (`+0.04` fixed/thumbs_up, `-0.03` dismissed/thumbs_down, `-0.08` deleted, deprecating below `0.35`).

## PR Review Agent (`harness/agents/review/`)

- **Prompt caching (`prompt.py`):** Orders `ChatRequest.system_blocks` from most stable to most volatile (`rubric + JSON schema` → `org rules + repo rules` → `code neighbors`) with user diff content last so Anthropic/Gemini prompt caches hit across PRs.
- **Validation (`agent.py:validate`):** Parses `ReviewOutput` against `review_output_schema()`, verifies `code_snippet` appears in the file's diff (`snippet_found`), validates `line_start`/`line_end`/`side` against parsed `diff_hunks` (`anchor_valid`), drops unverified or `cited_rule_ids` hallucinations, and sorts findings by severity (`critical` → `low`) marking the top `review.max_inline_comments` (`10`) for inline posting.
- **Sinks (`sinks.py`):**
  - `GitHubSink`: fences on `lock_token` and `head_sha`, minimizes earlier bot reviews for the same head via GraphQL, posts one advisory `COMMENT` review (falling back to body-only on GitHub `422`), attaches comment IDs, and inserts `reviews`.
  - `CaptureSink`: records `is_shadow = true` rows for shadow-week validation and offline evals without touching GitHub or PR state.
- **Online feedback (`harness/feedback.py`):** Maps resolved review threads (`fixed` when `position` becomes `null`, else `dismissed`), deleted comments (`deleted`), and `ReactionsPoller` `+1`/`-1` reactions back to `finding_feedback` via hidden `<!-- pg-swe-harness:finding_id=... -->` markers.
