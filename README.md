# pg-swe-harness

[![CI](https://github.com/prabhjot1985/pg-swe-harness/actions/workflows/ci.yml/badge.svg)](https://github.com/prabhjot1985/pg-swe-harness/actions/workflows/ci.yml)
[![Build & Publish Docker Images](https://github.com/prabhjot1985/pg-swe-harness/actions/workflows/docker-publish.yml/badge.svg)](https://github.com/prabhjot1985/pg-swe-harness/actions/workflows/docker-publish.yml)

An open-source, self-hosted **autonomous software-engineering agent harness** built on **PostgreSQL + `pgvector`**. It picks up coding tasks from your issue tracker, works on them in isolated sandboxes, opens pull requests, reviews every PR with codebase and team context, and learns your team's conventions from merged work.

You can run it on your own infrastructure. Ready-made Terraform stacks deploy it to **AWS** or **Oracle Cloud (OCI)** as an always-on service.

> **Status:** Design phase. The architecture and the specs for the Code, Wiki and PR Review agents are written (`v1`). The Task Orchestrator spec is a **draft**, and the Terraform stacks below are **proposed** with no spec yet. Nothing is implemented yet.

---

## Why pg-swe-harness?

Most AI engineering tools fall into one of two groups:
* **Stateless wrappers** around a diff or a prompt. They don't know your repo's architecture or how your team works.
* **Sprawling stacks** that need separate queues, caches, vector databases and SaaS control planes.

pg-swe-harness uses **one stateful dependency, Postgres**. All agents share memory, coordination, budgets and evals through it. It runs on infrastructure you control, with your own model keys.

---

## What it does

| Loop | Trigger | Outcome |
|---|---|---|
| **Build** | An issue is marked ready for an agent (label, assignment or `/agent` comment) | The Task Orchestrator implements the change in a sandbox, runs the tests and opens a **draft PR** linked to the issue |
| **Review** | A PR is opened or updated (by a human or an agent) | The PR Review Agent posts line-anchored findings on security, logic and observability |
| **Iterate** | Review comments, failing CI or `/agent fix` on an agent PR | The Task Orchestrator pushes follow-up commits, up to a set iteration and cost budget |
| **Learn** | A PR is merged | Code memory and team conventions (wiki) are updated, and later tasks and reviews use them |

**Humans stay in charge of merges.** Agents push only to `agent/*` branches and open draft PRs. v1 never merges automatically.

---

## Agents

| Agent | Role | Runs repo code? | Spec |
|---|---|---|---|
| **Code Agent** | Codebase memory: diff fetching, noise pruning, Tree-sitter AST summaries, per-file vector memory (`agent_code_embeddings`) | No | [`code-agent/spec.md`](./code-agent/spec.md) |
| **Wiki Agent** | Team conventions: pulls org- and repo-level rules from merged PRs and review feedback (`agent_wiki_knowledge`), with dedupe and supersession | No | [`wiki-agent/spec.md`](./wiki-agent/spec.md) |
| **PR Review Agent** | Combines Code and Wiki context in a prompt-cache-friendly layout, reviews for security, logic and observability, and checks line anchors before posting | No | [`review-agent/spec.md`](./review-agent/spec.md) |
| **Task Orchestrator** *(draft)* | Autonomous implementer: turns an issue into a tested PR by driving a pluggable coding-agent runtime inside an isolated sandbox | **Yes, sandboxed** | [`task-orchestrator/spec.md`](./task-orchestrator/spec.md) |

The Task Orchestrator is the only component that runs untrusted repository code. The review and memory paths keep their guarantee that repo code is never executed (`core.hooksPath=/dev/null`, no checkout scripts). That split lets the review path run on cheap shared workers while builds get strong isolation.

---

## How it runs all day

```
 Task sources                    Control plane (always on)                     Sandboxed runners (ephemeral)
 ────────────                    ─────────────────────────                     ─────────────────────────────
 GitHub Issues / Projects ─┐     ┌───────────────────────────┐
 Jira (adapter)           ─┼───► │ API (webhooks + pollers)  │
 /agent PR comments       ─┘     │  verify, dedupe, enqueue  │
                                 └────────────┬──────────────┘
                                              ▼
                                 ┌───────────────────────────┐   claim (SKIP LOCKED,
                                 │ PostgreSQL + pgvector     │◄── per-tenant caps,
                                 │ jobs · memory · spend ·   │    spend ceilings)
                                 │ evals · task state        │
                                 └────────────┬──────────────┘
                                              ▼
                                 ┌───────────────────────────┐   launch 1 sandbox    ┌──────────────────────────┐
                                 │ Workers                   │ ───────────────────►  │ Fargate task / OCI       │
                                 │ review · memory · task    │   per task            │ Container Instance       │
                                 │ orchestration             │ ◄───────────────────  │ clone → setup → agent    │
                                 └────────────┬──────────────┘   result + patch      │ → tests → push branch    │
                                              │                                      └──────────────────────────┘
                                              ▼                                          egress via allowlist proxy
                                 Draft PR ─► PR Review Agent ─► Task Orchestrator iterates ─► human merges ─► Learn
```

**Lifecycle of a task:**
1. **Intake.** A task source adapter turns an issue into a `TaskSpec`: title, body, acceptance criteria, repo, base branch and budget. It is stored as a `task` job.
2. **Context.** The Code Agent and Wiki Agent build a context bundle: related files plus team rules. The bundle is written into the workspace as `AGENTS.md` / `CLAUDE.md`, so any runner picks it up natively.
3. **Sandbox.** The worker starts one fresh container for this task. It clones the repo with a short-lived token scoped to that repo, then runs the repo's setup (see below).
4. **Run.** The selected coding-agent runtime works headless until it finishes or hits a limit: wall-clock time, tokens or dollars.
5. **Verify.** The harness runs the repo's test and lint commands itself, rather than trusting the agent's own report. Failing work is retried within budget or reported back on the issue.
6. **Publish.** The worker, not the sandbox, pushes `agent/<issue>-<slug>`, opens a draft PR and updates the issue/Project status.
7. **Iterate and learn.** Review findings and CI failures re-queue the task with that feedback, up to `task.max_iterations`. On merge, the memory update jobs run.

**Scheduled background work.** Code-memory backfill, wiki consolidation, eval runs and, optionally, maintenance tasks you opt into (dependency bumps, flaky-test triage). These run as low-priority jobs that use spare capacity.

---

## Design decisions

### 1. Coding-agent runtime: pluggable, bring your own

The harness does not build its own coding agent. It **orchestrates existing headless coding agents** through a small `AgentRunner` interface (task + workspace + context + budget → result), so you can swap runtimes and compare them on the same eval suite.

| Runner | Headless mode | License | Notes |
|---|---|---|---|
| **Claude Code** | `claude -p` / Claude Agent SDK | Proprietary CLI (free to install, BYO API key) | Strong at multi-step, repo-wide changes; reads `CLAUDE.md` |
| **OpenAI Codex CLI** | `codex exec` | Apache-2.0 | Fully open source; reads `AGENTS.md` |
| **OpenHands** | headless / CLI mode | MIT | Fully open, works with any model including self-hosted; heavier runtime |
| **Aider** *(later)* | scripted mode | Apache-2.0 | Lightweight, any model |

**Recommendation:** ship the **Claude Code** and **Codex CLI** adapters in v1. The operator chooses one per deployment or per repo with `agent.runner`. Add **OpenHands** for teams that need an all-open-source or self-hosted-model stack. Each runner's built-in sandbox is turned off or set to permissive, because the harness provides the outer sandbox. For unattended operation, use API keys, not personal subscriptions.

### 2. Sandbox: one ephemeral container per task

| Concern | Choice |
|---|---|
| Isolation unit | One container per task, destroyed afterwards. No shared state between tasks or tenants |
| AWS | **ECS on Fargate** run-tasks, each in its own lightweight VM, with no nodes to manage |
| OCI | **OCI Container Instances**: serverless, VM-isolated, created per task |
| Base image | `pg-swe-harness/sandbox` with common toolchains (Node, Python, Go, Java, Rust) plus all supported runner CLIs |
| Per-repo setup | Optional `.agentharness/setup.sh` and `test`/`lint` commands in `.agentharness/config.yml`; `.devcontainer/devcontainer.json` support later |
| Network | No inbound traffic. Outbound goes through an allowlist proxy: package registries, the harness LLM gateway, and git fetch only |
| Credentials | The sandbox gets a **read-only**, repo-scoped GitHub App token. The worker does the push. LLM calls go through the harness **LLM gateway**, which adds the real key and enforces the budget, so the key never enters the sandbox |
| Limits | CPU and memory per task size, wall-clock timeout, token/$ budget per task, and per-tenant concurrency caps |

**Known limit:** Fargate and Container Instances don't allow privileged containers, so repos whose tests need Docker (for example Testcontainers) won't work in v1. A later tier can add EKS/OKE nodes with Kata Containers or gVisor for those repos.

### 3. Where work comes from: your tracker, not a new one

pg-swe-harness **does not ship its own task manager**. The Postgres `jobs` table is an internal execution queue, not a board for humans. Tasks come in through a `TaskSource` interface, and status is written back to the tracker your team already uses.

| Source | Trigger | Status written back | Phase |
|---|---|---|---|
| **GitHub Issues** | Label `agent:ready`, assignment to the bot, or an `/agent` comment | Issue comments plus a linked draft PR | **v1 (default)** |
| **GitHub Projects (v2)** | Item moved to an "Agent Ready" status column | Updates the Project's `Status` field (In Progress → In Review) through GraphQL | **v1** |
| **PR comments** | `/agent fix …` on any PR | Follow-up commits | **v1** |
| **Jira Cloud** | Webhook on a status transition or label | Issue transitions plus a comment linking the PR | v1.x |
| **Linear / GitLab** | — | — | Later (the `provider` column is already reserved) |

GitHub Issues + Projects is the default because the GitHub App already has to be installed for PRs and reviews. That gives one auth model, one set of webhooks and no extra system to run.

---

## Running locally

**Prerequisites:** Docker (Docker Desktop, colima or OrbStack), GNU make, Python 3.12+ (only for native runs, tests and evals). `make help` lists every target.

All agents (Code, Wiki and Review agents and the Task Orchestrator) run inside the **worker**; the API takes GitHub webhooks and serves the operator API; the gateway and egress proxy are only used by Task Orchestrator sandboxes.

### 1. Configure

```sh
make env        # creates deploy/docker-compose/.env and secrets/ placeholders (git-ignored)
```

Edit `deploy/docker-compose/.env`:

| Variable | Required | What it is |
|---|---|---|
| `HARNESS_WEBHOOK_SECRET` | yes | Secret the GitHub App signs webhooks with (any random string locally: `openssl rand -hex 32`) |
| `HARNESS_ADMIN_TOKEN` | yes | Bearer token for `/admin/*` (any random string locally) |
| `HARNESS_LLM_PROVIDER` | no (`anthropic`) | `anthropic`, `gemini`, or `openai` (switches default review, summary, embedding, and task models/runner) |
| `ANTHROPIC_API_KEY` | for Anthropic | Anthropic model key. Only the worker and gateway receive it |
| `GEMINI_API_KEY` | for Gemini | Google Gemini API key (also powers 1536-dim embeddings and the `gemini` runner). Only the worker and gateway receive it |
| `OPENAI_API_KEY` | for OpenAI / Codex | OpenAI API key (powers Codex review/chat models, `codex` runner, and 1536-dim embeddings). Only the worker and gateway receive it |
| `HARNESS_GITHUB_APP_ID` | for real PRs | Numeric id of your GitHub App (register it from [`deploy/github-app-manifest.json`](./deploy/github-app-manifest.json)) |
| `HARNESS_GITHUB_APP_SLUG` | for real PRs | App slug; events from `<slug>[bot]` are ignored |
| `HARNESS_REVIEW_MODE` | no (`shadow`) | `shadow` records reviews without posting; `live` posts them |
| `HARNESS_TASK_ENABLED` | no (`false`) | `true` turns on the Task Orchestrator (issue → draft PR); repos must also be enabled per tenant |
| `DOCKER_GID` | for tasks | Group of `/var/run/docker.sock` (`0` on Docker Desktop, `stat -c %g /var/run/docker.sock` on Linux) |

And the two secret files (leave them empty to boot the stack without GitHub/embeddings):

| File | What it is |
|---|---|
| `deploy/docker-compose/secrets/github-app.pem` | GitHub App private key |
| `deploy/docker-compose/secrets/embedding-api-key` | Key for an OpenAI-compatible `/v1/embeddings` endpoint (not needed when `HARNESS_LLM_PROVIDER=gemini` or `openai`) |

Every other setting in [`harness/config.py`](./harness/config.py) can be overridden with `HARNESS_<NAME>` (e.g. `HARNESS_REVIEW_MODEL`, `HARNESS_WORKER_CONCURRENCY`, `HARNESS_TASK_MAX_USD_PER_RUN`); nested values use `__`.

### 2. Run everything

```sh
make sandbox-image   # once; only needed for the Task Orchestrator
make up              # Postgres + pgvector, migrations, API (:8080), worker, gateway, egress proxy
make logs S=worker   # follow one service (omit S for all)
make status          # GET /admin/status with your admin token
make down            # stop (make clean also drops the database volume)
```

Webhooks go to `POST http://localhost:8080/webhooks/github`; forward a GitHub App's deliveries with `smee.io` or `gh webhook forward`. Check the App's grant with `make doctor`. Shadow-week labelling, going live and enabling tasks per repo are described in [`deploy/docker-compose/README.md`](./deploy/docker-compose/README.md).

### 3. Onboard a repository or project (without a UI)

Until the Tenant Portal UI is built, there are two separate roles: **you (the operator)** run the harness and create the GitHub App once; **any repo owner / user** simply installs that App on their repository and assigns issues in GitHub.

#### A. Operator setup (once per harness deployment)

1. **Create the GitHub App once** (**GitHub Settings → Developer settings → GitHub Apps → New GitHub App**):
   - Leave **Callback URL** blank and keep **Workflows** at *No access*.
   - Copy permissions and subscribed events from [`deploy/github-app-manifest.json`](./deploy/github-app-manifest.json).
   - If other GitHub users or organizations will install it on their repos, enable **Public** (**App settings → Advanced → Make public**).
2. **Wire webhooks & start the harness:**
   - Set **Webhook URL** to your HTTPS forwarder pointing at `http://localhost:8080/webhooks/github` — e.g. a [`smee.io`](https://smee.io) channel (`npx smee-client --url https://smee.io/<channel> --target http://localhost:8080/webhooks/github`) or `cloudflared` / `ngrok` (`https://<tunnel>/webhooks/github`) — and set **Webhook secret** to match `HARNESS_WEBHOOK_SECRET` in `deploy/docker-compose/.env`.
   - Generate a private key and save it to `deploy/docker-compose/secrets/github-app.pem`.
   - Start the stack (`make up`), keep your webhook forwarder running, and verify the App with `make doctor`.

#### B. Repo owner / user onboarding (for each repo or project)

1. **Install the App *(repo owner)*:**
   - Open `https://github.com/apps/<your-app-slug>/installations/new` and select the repo(s) to onboard. The repo owner does **not** create a GitHub App or touch `.env` or Docker.
   - GitHub automatically sends an `installation.created` webhook to the harness, records the tenant, and queues `repo_backfill`.
2. **Enable tasks & reviews *(operator step until the Tenant Portal UI is built)*:**
   - Run `make status` (or `make doctor`) to get the new `installation_id`. *(If the App was installed before `make up` and the webhook forwarder were running, open **GitHub App → Advanced → Recent Deliveries** and click **Redeliver** on the `installation` event.)*
   - Ensure `HARNESS_TASK_ENABLED=true` in `deploy/docker-compose/.env`, then enable the repo via the Operator API:
     ```sh
     H="Authorization: Bearer $HARNESS_ADMIN_TOKEN"
     curl -X PUT -H "$H" -H 'Content-Type: application/json' \
       -d '{"review": {"mode": "live"}, "task": {"enabled_repos": ["owner/repo"], "max_usd_per_run": 3}}' \
       http://localhost:8080/admin/installations/<installation_id>/settings
     ```
3. **Optional repo config *(repo owner)*:**
   - Add `.agentharness/config.yml` (`test_commands`, `lint_commands`, `sandbox_size`) and `.agentharness/setup.sh` if the repo needs custom commands; otherwise `pytest`, `npm test`, `go test`, `cargo test`, and `mvn test` are auto-detected.
4. **Assign & watch tasks:**
   - **Repo owner (in GitHub):** add the `agent:ready` label or comment `/agent` (or `/agent <instructions>`) on an issue, or move an issue into an **`Agent Ready`** column on a GitHub Projects v2 board. The issue label swaps to `agent:working`, status comments and a draft PR appear with test results and cost, and `/agent stop` or `/agent fix <details>` control the run.
   - **Operator (local / Operator API):** inspect or cancel runs with `GET /admin/tasks?installation_id=<id>&status=running`, `GET /admin/tasks/<task_id>?installation_id=<id>`, `POST /admin/tasks/<task_id>/cancel?installation_id=<id>`, `make logs S=worker`, or `docker logs -f harness-run-<run_id>`.

### 4. Iterate natively (optional)

```sh
make install         # .venv with dev extras
make db migrate      # only Postgres in Docker, migrations from your checkout
make api             # in one terminal  (stop the compose api first if it is running)
make worker          # in another: runs all agents
```

Native targets read the same `.env` and secret files and connect to `localhost:5432`.

### 5. Tests, lint, evals

```sh
make check            # ruff + full pytest against a disposable Postgres on :5433 (what CI runs)
make test-unit        # pytest without a database
make eval-guardrails  # Task guardrail suite: deterministic, no model calls, must be 100%
make eval-review      # review suites (calls models, costs money)
make eval-tasks       # task suites (calls models, needs the sandbox image)
```

---

## Deployment

| Target | Path *(planned)* | What it provisions |
|---|---|---|
| **Local / dev** | `deploy/docker-compose/` | Postgres + pgvector, API, workers, sandboxes run as local Docker containers |
| **AWS** | `deploy/terraform/aws/` | VPC with private subnets, **RDS for PostgreSQL** (pgvector), ECS Fargate services (API + workers), on-demand Fargate sandbox tasks, ALB for webhooks, egress proxy, LLM gateway, Secrets Manager, ECR, CloudWatch |
| **Oracle Cloud** | `deploy/terraform/oci/` | VCN with private subnets, **OCI Database with PostgreSQL** (pgvector), Container Instances (API, workers, per-task sandboxes), Load Balancer, egress proxy, LLM gateway, OCI Vault, OCIR, OCI Logging |

Each stack has the same module structure (`network`, `database`, `control-plane`, `sandbox-runner`, `secrets`, `observability`). The main inputs are: GitHub App credentials, the LLM provider and key, `agent.runner`, sandbox size, and monthly spend ceilings.

### Container Images (Docker Hub)

| Image | Dockerfile | Purpose |
|---|---|---|
| `<dockerhub-user>/pg-swe-harness` | [`Dockerfile`](./Dockerfile) | Core control-plane image (`api`, `worker`, `migrate`, `gateway`, `egress-proxy`) |
| `<dockerhub-user>/pg-swe-harness-portal` | [`portal/Dockerfile`](./portal/Dockerfile) | Tenant Portal web UI served via nginx |
| `<dockerhub-user>/pg-swe-harness-sandbox` | [`deploy/sandbox/Dockerfile`](./deploy/sandbox/Dockerfile) | Ephemeral Task Orchestrator sandbox with toolchains and coding-agent CLIs |

[`.github/workflows/docker-publish.yml`](./.github/workflows/docker-publish.yml) builds multi-arch (`linux/amd64`, `linux/arm64`) images and publishes them to Docker Hub on pushes to `main`, `v*` tags, and manual dispatch once `DOCKERHUB_USERNAME` and `DOCKERHUB_TOKEN` repository secrets are configured in **Settings → Secrets and variables → Actions**.

---

## Key properties

* **Single stateful dependency.** Postgres + `pgvector` is the relational store, HNSW vector store (`iterative_scan`), durable fair-share job queue (`FOR UPDATE SKIP LOCKED`), spend ledger, task state and eval store.
* **Multi-tenant.** `installation_id` isolation on every table, optional Row-Level Security, per-tenant concurrency caps, shared GitHub rate-limit cooldowns and monthly USD spend ceilings that cover both review and task work.
* **Safe by default.** The review path never executes code. The task path runs code only in disposable, network-restricted sandboxes. Fork PRs are off by default. Agents never merge.
* **Prompt-cache first.** The static rubric and org rules go at the start of the prompt; per-PR or per-task content goes last.
* **Evals before promotion.** The same pipeline runs against golden suites through a swappable `GitHubSink` / `CaptureSink`, with a worst-of-3 promotion gate. Task Orchestrator runners are scored on resolved-issue rate, test pass rate and cost per task.

---

## Documentation

| Document | Scope |
|---|---|
| [`docs/architecture.md`](./docs/architecture.md) | Processes, ports, Postgres state ownership, end-to-end data flows, security boundaries |
| [`docs/components/index.md`](./docs/components/index.md) | Component docs: API, Worker/Queue, Agents, Task Orchestrator, Sandbox, Gateway, Egress Proxy, Spend, Evals |
| [`docs/local-development.md`](./docs/local-development.md) | Local Docker Compose setup, Gemini vs Anthropic config, UI-free onboarding, troubleshooting |

---

## Specifications

| Document | Scope |
|---|---|
| [`spec.md`](./spec.md) | Shared platform architecture, multi-tenant Postgres + `pgvector` DDL, fair-share queue, security/RLS, spend ledger, observability, cross-agent eval gate |
| [`code-agent/spec.md`](./code-agent/spec.md) | Sandboxed git workspace, pruning, Tree-sitter AST fallback, `agent_code_embeddings`, `CodeContextPayload` contract |
| [`wiki-agent/spec.md`](./wiki-agent/spec.md) | Team-convention extraction, org vs. repo scoping, semantic dedupe/supersession, `WikiGuardrailsPayload` contract |
| [`review-agent/spec.md`](./review-agent/spec.md) | Prompt-cache ordering, observability rubric, diff-hunk anchor validation, `GitHubSink` / `CaptureSink`, online feedback loop |
| [`task-orchestrator/spec.md`](./task-orchestrator/spec.md) *(draft)* | `TaskSource`, `SandboxProvider` and `AgentRunner` interfaces, sandbox lifecycle, LLM gateway, verification and diff guardrails, iteration loop, task evals |
| `deploy/README.md` *(planned)* | Terraform modules for AWS and OCI, sizing, upgrades, teardown |

---

## Open questions

Input on these is welcome; please open a discussion.
* Should tasks also run on GitLab/Bitbucket in v1.x, or should Jira come first?
* Should the sandbox tier for Docker-in-tests (Kata/gVisor on EKS/OKE) be part of v1?
* Should a single task be able to run on several runners at once and keep the best PR (a "best-of-N" mode)?

---

## Repository hygiene (public OSS rules)

This repository is public. Never commit:
* GitHub App private keys (`*.pem`, `*.key`), webhook secrets, or OAuth/installation tokens
* `.env` files, `*.tfvars` with real values, Terraform state, database credentials, or LLM API keys
* Proprietary customer/tenant code, PR diffs, issue contents, or private webhook payloads

See [`SECURITY.md`](./SECURITY.md) and [`CONTRIBUTING.md`](./CONTRIBUTING.md) before opening a PR.

---

## Contributing & license

* Contributions are welcome. See [`CONTRIBUTING.md`](./CONTRIBUTING.md) and [`CODE_OF_CONDUCT.md`](./CODE_OF_CONDUCT.md).
* Licensed under the [Apache License 2.0](./LICENSE).
