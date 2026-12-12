# Worker & Job Queue (`harness worker`)

Stateless background worker pool ([harness/worker.py](../../harness/worker.py)) backed by a durable PostgreSQL fair-share job queue ([harness/jobs/queue.py](../../harness/jobs/queue.py)) with no external message broker.

## Data flow

```
jobs (Postgres) ──► queue.claim() (FOR UPDATE OF j SKIP LOCKED)
                     ├─ fair-share: ORDER BY priority DESC, running_per_install ASC, run_at ASC
                     ├─ respects installation status = 'active' & rate_limit_reset_at
                     ├─ respects per-tenant queue.max_concurrent_per_install
                     └─ serial_key mutex via partial unique indexes
                          │
                          ▼
               Worker.execute(job) + _heartbeat() every 30s
                     ├── review             ──► handle_review (Code + Wiki fan-out -> Review)
                     ├── code_memory_update ──► handle_code_memory (merge -> embeddings)
                     ├── wiki_memory_update ──► handle_wiki_memory (merge -> wiki rules)
                     ├── repo_backfill      ──► handle_backfill (chunked default-branch index)
                     ├── wiki_reembed       ──► handle_wiki_reembed
                     ├── task_start         ──► orchestrator.handle_task_start
                     └── task_finalize      ──► orchestrator.handle_task_finalize
```

## Important code pieces

- **Priorities & serialization (`harness/jobs/queue.py`):**
  - `PRIORITY`: `task_finalize` (`12`) > `review` (`10`) > `code_memory_update` / `wiki_memory_update` (`5`) > `task_start` (`3`) > `repo_backfill` / `wiki_reembed` (`1`).
  - Partial unique indexes (`jobs_one_pending_per_key`, `jobs_one_running_per_key` in `0001_initial.sql`) guarantee at most one pending and one running job per `serial_key` (`review:<repo>:<pr>`, `code:<repo>`, `wiki:<repo>`, `task:<id>`, `wiki_reembed:<iid>`).
  - `enqueue()` coalesces duplicate pending keys (`_coalesce_new`): newer `review` overwrites payload, memory jobs append `merges[]`, `repo_backfill` replaces pending `code_memory_update`, and `task_start` merges via `merge_task_start`.
- **Leases, fencing & retries (`harness/worker.py`, `harness/jobs/queue.py`):**
  - Every `claim()` issues a random UUID `lock_token`. `heartbeat()`, `save_payload()`, `complete()`, `requeue()`, and `_dead()` all assert `id = :id AND lock_token = :token AND status = 'running'`, raising `LeaseLost` on mismatch so the worker cancels and discards work.
  - `backoff(attempts)` retries after `60s`, `5m`, and `30m`.
  - `Defer` (e.g. spend ceiling on memory work or sandbox concurrency cap) returns the job to `pending` with `refund_attempt=True`.
  - `RateLimited` sets `installations.rate_limit_reset_at` (pausing that tenant across all workers) and refunds the attempt.
- **Periodic maintenance loops (`Worker.run`):**
  Each loop acquires a Postgres advisory lock (`pg_try_advisory_xact_lock` or session `pg_try_advisory_lock` across network calls) so only one worker runs it at a time:
  - `LOCK_REAPER` (`60s`): reaps stale jobs whose `locked_at` exceeded `lease_timeout_s` (`300s`).
  - `LOCK_RETENTION` (`1h`): prunes `done` (`7d`), `dead` (`30d`), and `webhook_deliveries` (`7d`).
  - `LOCK_WIKI_FEEDBACK` (`1h`): adjusts `agent_wiki_knowledge.confidence` from `finding_feedback`.
  - `LOCK_SANDBOX_REAPER` (`60s`): terminates timed-out, silent, cancelled, or orphan sandboxes (`orchestrator.reap`).
  - `LOCK_REACTIONS` (`15m`): polls GitHub `+1`/`-1` reactions on posted findings (`ReactionsPoller`).
- **Database pools & migrations (`harness/db/pool.py`, `harness/db/migrate.py`):**
  - `worker_pool` sets `statement_timeout = 15000ms` (`HARNESS_WORKER_STATEMENT_TIMEOUT_MS`) and sizes to `worker_concurrency * 2 + 2`.
  - `migrate()` applies `harness/db/migrations/NNNN_*.sql` sequentially under advisory lock `0x6861726E657373`.
- **Service wiring (`harness/services.py`):**
  - `build_services()` builds `Services(chat, embedder, github_for, open_workspace, open_push_workspace, sandbox)` and caches `GitHubClient` instances per installation.
