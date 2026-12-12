# pg-swe-harness Architecture

How the processes fit together: what each one does, the ports it listens on, where state lives, and the data flows for PR reviews, merge learning, and sandboxed issue implementation. [spec.md](../spec.md) holds the platform requirements (`§n` refers to it); each component has its own page under [components/](components/index.md).

## Processes

```
                 GitHub (webhooks + REST / GraphQL API)
                        │                     ▲
   HMAC-SHA256          │                     │ App JWT + installation tokens
   POST /webhooks/github│                     │ (minted in memory, 1 h TTL)
                        ▼                     │
               ┌────────────────┐     ┌───────┴────────┐     ┌────────────────────┐
               │   api (:8080)  │────►│  PostgreSQL +  │◄────│  worker (1..N)     │
               │ FastAPI intake,│     │  pgvector      │     │  Code, Wiki,       │
               │ /admin/*,      │     │  (:5432)       │     │  Review, Tasks     │
               │ /task-runs/*   │     └───────▲────────┘     └─────────┬──────────┘
               └───────▲────────┘             │                        │
                       │                      │ meter + allowlist      │ Docker Engine API /
         callbacks     │              ┌───────┴───────┐                │ ECS Fargate RunTask
         (run token)   │              │               │                ▼
                       │     ┌────────┴───┐   ┌───────┴───────┐  ┌─────────────────┐
                       ├─────│  gateway   │   │ egress-proxy  │  │ sandbox (ephem.)│
                       │     │  (:8090)   │   │   (:3128)     │  │ agent -> verify │
                       │     └────────────┘   └───────────────┘  └─────────────────┘
                       │            ▲                 ▲                  │
                       └────────────┴─────────────────┴──────────────────┘
                                 `harness-sandbox` internal network
```

| Process | Module / Doc | Listens on | State |
|---|---|---|---|
| `harness api` | [api](components/api.md) | `:8080`: `/webhooks/github`, `/admin/*`, `/task-runs/*`, `/healthz`, `/readyz` | Stateless; reads/writes Postgres, holds `GitHubApp` key to mint read-only `git-token`s |
| `harness worker` | [worker](components/worker.md) | — (polls `jobs`) | Stateless; ephemeral scratch git clones per job, deleted on completion |
| `harness gateway` | [gateway](components/gateway.md) | `:8090`: `/anthropic/*`, `/openai/*`, `/gemini/*`, `/healthz` | Stateless; holds real LLM keys, meters tokens & enforces run/tenant budgets |
| `harness egress-proxy` | [egress](components/egress.md) | `:3128`: HTTP + `CONNECT` proxy | In-memory 60 s allowlist cache backed by Postgres `task_runs` / `installations` |
| `harness-sandbox` | [sandbox](components/sandbox.md) | — (per-run container) | Ephemeral `/work`; drops from `root` to `agent` (1001) and `verify` (1002) |
| `postgres` (`pgvector`) | — | `:5432` | Single stateful dependency: tenants, repos, PRs, reviews, vectors, jobs, spend, tasks, evals |

## Where state lives

Every tenant-owned table carries `installation_id` with `ON DELETE CASCADE` from `installations` so uninstalling the GitHub App purges all tenant data immediately.

| What | Table(s) | Owner |
|---|---|---|
| Tenants, repos, webhook idempotency | `installations`, `repositories`, `webhook_deliveries` | [api](components/api.md) (`harness/intake.py`) |
| Durable fair-share queue | `jobs` (`FOR UPDATE SKIP LOCKED`, `serial_key` unique indexes) | [worker](components/worker.md) (`harness/jobs/queue.py`) |
| PRs, reviews, shadow labels, feedback | `pull_requests`, `reviews`, `finding_labels`, `finding_feedback` | [agents](components/agents.md) (`harness/agents/review/`) |
| Code & convention vector memory | `agent_code_embeddings`, `agent_wiki_knowledge`, `agent_wiki_candidates` | [agents](components/agents.md) (`code/`, `wiki/`) |
| Monthly token & USD ledger | `installation_usage_monthly` | [llm-and-spend](components/llm-and-spend.md) (`harness/spend.py`) |
| Autonomous tasks & sandbox runs | `tasks`, `task_runs` | [tasks](components/tasks.md) (`harness/tasks/`) |
| Offline eval suites & baselines | `eval_cases`, `eval_runs` | [evals](components/evals.md) (`harness/evals/`) |

## Data flows

### 1. Pull request review (`pull_request` webhook → `review` job)

1. GitHub sends `pull_request` (`opened`, `synchronize`, `reopened`, `ready_for_review`, or base `edited`) to `POST /webhooks/github`.
2. `api` verifies `X-Hub-Signature-256`, deduplicates `X-GitHub-Delivery` in `webhook_deliveries`, upserts `pull_requests`, checks the review gate (active repo, fork policy, draft policy, `last_reviewed_sha`), and enqueues a `review` job with `serial_key = review:<repo_id>:<pr_number>`.
3. `worker` claims the job via `queue.claim()`, checks `spend.spend_status()`, and creates an in-progress `harness/review` check run (in `live` mode).
4. `handle_review` fetches the PR changed files once and fans out with `asyncio.gather`:
   - **Code Agent** (`60 s` timeout): clones/fetches into an isolated scratch repo with hooks disabled, prunes lockfiles/generated files, builds diffs or Tree-sitter AST summaries, and queries `agent_code_embeddings` (`hnsw.iterative_scan = 'relaxed_order'`).
   - **Wiki Agent** (`10 s` timeout, degrades gracefully): queries `agent_wiki_knowledge` for org-wide and repo-scoped rules.
5. **Review Agent** assembles a prompt-cache-ordered `ChatRequest` (static rubric + rules first, PR diff last), validates JSON output and diff-hunk line anchors, and publishes through `GitHubSink` (`live`) or `CaptureSink` (`shadow`).
6. If the PR is `is_agent_authored`, `orchestrator.on_review` queues another task iteration for findings at or above `task.autofix_min_severity`.

### 2. Merge learning (`pull_request.closed` with `merged = true`)

1. If the PR merged into `default_branch`, `api` enqueues `code_memory_update` (`serial_key = code:<repo_id>`) and `wiki_memory_update` (`serial_key = wiki:<repo_id>`), coalescing concurrent merges into `payload.merges[]`.
2. `handle_code_memory` re-summarizes and re-embeds changed/added files (or enqueues `repo_backfill` if the merge touched `>= MAX_PR_FILES` or a rename).
3. `handle_wiki_memory` extracts convention candidates from PR text and write-access human review comments, checks vector similarity (`> 0.92` duplicate, `0.82–0.92` LLM classify), reinforces duplicates, supersedes evolved repo rules, or flags org-rule conflicts in `agent_wiki_candidates`.

### 3. Autonomous task (`issues` / `issue_comment` / `projects_v2_item` → draft PR)

1. `api` (`harness/tasks/intake.py`) matches `agent:ready`, `/agent` comments, or Projects v2 `Agent Ready` transitions, creates/updates the `tasks` row, and enqueues `task_start` (`serial_key = task:<task_id>`).
2. `handle_task_start` verifies the triggering human's repo write permission via GitHub, checks repo opt-in and budgets, assembles `CodeNeighbor` + `WikiRule` context, creates a `task_runs` row with a per-run secret token (`sha256` stored as `run_token_hash`), mints a repo-scoped read-only GitHub token, and launches an ephemeral sandbox (`DockerProvider` or `FargateProvider`).
3. Inside the sandbox, `harness-sandbox` calls `POST /task-runs/{id}/started`, clones the repo, writes `CLAUDE.md` / `AGENTS.md` / `GEMINI.md`, runs `.agentharness/setup.sh` as `agent`, and invokes the headless runner CLI (`claude-code`, `codex`, or `gemini`) pointed at `gateway` (`:8090`) and `egress-proxy` (`:3128`).
4. `harness-sandbox` clones the workspace cleanly to `/work/verify`, runs test/lint commands as `verify` (with optional in-run test retries), packs a git bundle, and posts the result + bundle to `POST /task-runs/{id}/complete`, which enqueues `task_finalize` (priority `12`).
5. `handle_task_finalize` verifies the bundle and runs authoritative worker-side guardrails (forbidden paths, diff size caps, secret scan, skip-marker flags, stripping injected harness instruction markers), pushes `agent/<n>-<slug>` with `--force-with-lease`, opens/updates a draft PR, and updates issue/Project status.
6. Review findings (`on_review`), `check_suite` failures on agent PRs, or `/agent fix` comments trigger follow-up iterations up to `task.max_iterations`.

## Security boundaries

- **No untrusted code execution on workers:** Code, Wiki, and Review agents run git with `core.hooksPath=/dev/null`, `protocol.file.allow=never`, and symlink-escape checks (`harness/agents/code/workspace.py`). Only sandboxes execute repository code.
- **Credential isolation in sandboxes:** Sandboxes never hold provider API keys (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`) or push tokens. They hold only a single per-run token (`HARNESS_RUN_TOKEN`) and a read-only repo-scoped clone token. In `deploy/docker-compose/docker-compose.yml`, `api` and `egress-proxy` (which share the `harness-sandbox` network) explicitly clear all LLM keys.
- **Separate DB pools:** `api_pool` (`harness/db/pool.py`) serves webhook acks without a statement timeout so vector bursts in `worker_pool` (`statement_timeout = 15s`) cannot block intake.
- **Per-user sandbox isolation:** Inside the container, `agent` (`uid 1001`) runs setup and the LLM CLI, while `verify` (`uid 1002`) runs tests against a clean clone with an isolated `CARGO_HOME` (`$HOME/.cargo`).
