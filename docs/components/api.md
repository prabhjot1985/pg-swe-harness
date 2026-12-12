# API Server (`harness api`)

FastAPI control-plane entrypoint ([harness/api/app.py](../../harness/api/app.py)). Accepts GitHub webhooks, serves the authenticated Operator API, handles ephemeral sandbox callbacks, and exposes health probes. It never runs git, Tree-sitter, or LLM calls so webhook acks stay fast.

## Data flow

```
GitHub webhook ──► POST /webhooks/github (harness/api/app.py)
                     ├─ verify_signature() (current + previous secret, constant-time)
                     ├─ INSERT INTO webhook_deliveries ON CONFLICT DO NOTHING (dedupe)
                     └─ intake.apply_event() (single short Postgres tx)
                          ├─ installation / repository lifecycle -> repo_backfill
                          ├─ pull_request -> review gate -> review job / merge memory jobs
                          ├─ pull_request_review_{thread,comment} -> finding_feedback
                          └─ issues / issue_comment / check_suite / projects_v2_item
                               └─ task_intake -> task_start / cancel / request_iteration

Operator / Admin ──► /admin/* (Bearer HARNESS_ADMIN_TOKEN, harness/api/admin.py)
                     └─ status, spend, job retry, tenant settings, wiki governance,
                        shadow review labelling, task inspection & kill switch

Sandbox container ─► /task-runs/{run_id}/* (Bearer HARNESS_RUN_TOKEN, harness/tasks/callbacks.py)
                     ├─ POST /started   -> marks running, returns run_spec
                     ├─ POST /heartbeat -> renews last_heartbeat_at
                     ├─ POST /git-token -> mints 1h read-only token for one repo
                     └─ POST /complete  -> validates TaskRunResult + patch bundle, enqueues task_finalize
```

## Important code pieces

- **App factory & probes (`harness/api/app.py`):**
  - `create_app(settings)` opens `api_pool(settings)` (no statement timeout) and loads `GitHubApp` in `app.state.github_app` for minting sandbox git tokens.
  - `GET /healthz` checks process liveness; `GET /readyz` runs `SELECT 1` against Postgres (`503` on failure).
- **Webhook intake (`harness/intake.py`, `harness/github/webhooks.py`):**
  - `verify_signature` validates `X-Hub-Signature-256` against `[webhook_secret, webhook_secret_previous]` for zero-downtime secret rotation.
  - `apply_event` locks the installation row (`FOR UPDATE`), ignores unknown/suspended installations, updates `last_webhook_at`, and routes events.
  - `_pull_request` enforces the review gate order: active repo → fork policy (`security.allow_fork_prs`) → draft policy (`review.include_drafts`) → `head_sha == last_reviewed_sha` → enqueue `review`.
  - Bot-authored feedback events write only to `finding_feedback` (`harness/feedback.py`) and never enqueue reviews.
- **Task webhook triggers (`harness/tasks/intake.py`):**
  - `parse_command` parses `/agent [text]`, `/agent fix <text>`, and `/agent stop` on the first line of a comment.
  - `start_or_restart` deduplicates by `(installation_id, source, source_key)` and emits a notice job (`live` or `merged`) if already active/merged.
  - `request_iteration` holds triggers in `tasks.pending_feedback` whenever a `task_runs` row is active (`starting`, `running`, `reporting`).
- **Sandbox callbacks (`harness/tasks/callbacks.py`):**
  - `_auth` hashes `Bearer <token>` with SHA-256 and compares in constant time against `task_runs.run_token_hash`.
  - `_require_active` returns `409` once a run leaves `starting`/`running` or passes `deadline_at`, signalling the sandbox to stop.
  - `complete` enforces `max_patch_bytes`, preserves `budget_exceeded` if the gateway already flagged the run, stores `patch` (`BYTEA`), and enqueues `task_finalize`.
- **Operator API (`harness/api/admin.py`):**
  - `operator` dependency checks `Authorization: Bearer $HARNESS_ADMIN_TOKEN` with `hmac.compare_digest` and emits a structured `audit` log per call.
  - `PUT /admin/installations/{id}/settings` validates strict Pydantic overrides (`TenantSettings`), enforces `spend_max_ceiling_usd`, priced models (`review.model`, `summary.model`, `agent.model`), and runner allowlists (`agent.runner`).

## Key endpoints

| Endpoint | Purpose |
|---|---|
| `POST /webhooks/github` | Verified, deduplicated GitHub App webhook intake |
| `GET /healthz`, `GET /readyz` | Unauthenticated liveness and DB readiness probes |
| `GET /admin/status`, `GET /admin/spend` | Per-installation queue depth, PR failures, repo embedding status, monthly spend |
| `GET /admin/jobs`, `POST /admin/jobs/{id}/retry` | Inspect dead/pending jobs and re-queue dead jobs |
| `POST /admin/reviews/rerun` | Force a fresh review for a PR's current `head_sha` |
| `GET /admin/reviews/shadow`, `PUT /admin/reviews/{id}/findings/{fid}/label`, `GET /admin/reviews/shadow/report` | Shadow-week finding labelling and precision/readiness report |
| `GET/POST/PATCH /admin/wiki/rules`, `GET/POST /admin/wiki/candidates` | Seed, promote, deprecate, or resolve wiki rules and org conflicts |
| `GET /admin/tasks`, `GET /admin/tasks/{id}`, `POST /admin/tasks/{id}/cancel` | Inspect task runs, verification/costs, and trigger the kill switch |
| `POST /task-runs/{id}/{started,heartbeat,git-token,complete}` | Run-token authenticated sandbox lifecycle callbacks |
