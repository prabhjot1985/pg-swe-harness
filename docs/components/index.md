# pg-swe-harness Component Index

[architecture.md](architecture.md) shows how these pieces fit together: processes, ports, state tables, data flows, and security boundaries. [spec.md](../spec.md) holds the platform requirements (`§n` refers to it).

## Services

| Process / CLI | Doc | Purpose |
|---|---|---|
| `harness api` | [api.md](components/api.md) | Webhook intake (`POST /webhooks/github`), Operator API (`/admin/*`), sandbox callbacks (`/task-runs/*`) |
| `harness worker` | [worker.md](components/worker.md) | Fair-share job runner (`review`, `code_memory_update`, `wiki_memory_update`, `repo_backfill`, `wiki_reembed`, `task_start`, `task_finalize`) and periodic maintenance loops |
| `harness gateway` | [gateway.md](components/gateway.md) | Metered LLM proxy for sandboxes (`/anthropic/*`, `/openai/*`, `/gemini/*`): key injection and budget capping |
| `harness egress-proxy` | [egress.md](components/egress.md) | Outbound HTTP/`CONNECT` allowlist proxy for sandboxes (`:3128`) |
| `harness-sandbox` | [sandbox.md](components/sandbox.md) | Ephemeral in-container entrypoint + CLI runner adapters (`claude-code`, `codex`, `gemini`) |

## Core Subsystems

| Subsystem | Doc | Key modules |
|---|---|---|
| Review & Memory Agents | [agents.md](components/agents.md) | `harness/agents/code/`, `harness/agents/wiki/`, `harness/agents/review/`, `harness/agents/contracts.py`, `harness/feedback.py` |
| Task Orchestrator | [tasks.md](components/tasks.md) | `harness/tasks/orchestrator.py`, `intake.py`, `sources.py`, `spec.py`, `guardrails.py`, `sandbox.py` |
| LLM, Spend & Config | [llm-and-spend.md](components/llm-and-spend.md) | `harness/llm.py`, `harness/spend.py`, `harness/config.py`, `harness/tenant_settings.py`, `harness/cli.py` |
| Evaluation Harness | [evals.md](components/evals.md) | `harness/evals/runner.py`, `cases.py`, `scoring.py`, `mine.py`, `tasks.py`, `evals/` |

## Tests & Migrations

| Path | Covers |
|---|---|
| `harness/db/migrations/` | Plain-SQL schema migrations `0001_initial.sql` through `0004_m2_tasks.sql` |
| `tests/` | Unit tests (`test_unit.py`, `test_review_unit.py`, `test_tasks_parts.py`) and Postgres integration tests (`test_api.py`, `test_queue.py`, `test_agents.py`, `test_m1_rollout.py`, `test_tasks_flow.py`) |
| `evals/cases/` | Offline review ablation cases (`review/`) and task suites (`task/guardrails/`, `task/resolve/`, `task/no-op/`) |

## Building, Running and Deploying

| Doc | Covers |
|---|---|
| [local-development.md](local-development.md) | `make up`, Gemini vs Anthropic configuration, UI-free onboarding, `make` targets, troubleshooting |
| [../deploy/docker-compose/README.md](../deploy/docker-compose/README.md) | Shadow-week labelling, promoting tenants to `live`, and enabling Task Orchestrator repos |
| [../README.md](../README.md) | Project overview and quick start |

## Ports at a Glance

| Port | Process | Serves |
|---|---|---|
| `8080` | `harness api` | `POST /webhooks/github`, `/admin/*`, `/task-runs/*`, `/healthz`, `/readyz` |
| `8090` | `harness gateway` | `/anthropic/*`, `/openai/*`, `/gemini/*`, `/healthz` |
| `3128` | `harness egress-proxy` | HTTP & `CONNECT` allowlist proxy for sandboxes |
| `5432` | `postgres` (`pgvector:pg17`) | Platform database (compose stack; test DB uses `:5433`) |
