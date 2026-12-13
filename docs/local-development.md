# Running pg-swe-harness Locally

How to run the full stack locally with Docker Compose, switch between Google Gemini (`gemini-4-neon`), OpenAI Codex (`gpt-5.3-codex`), and Anthropic (`claude-*`), onboard a repository without a UI, run tests/evals, and troubleshoot common setup issues.

## Prerequisites

- **Docker** with Compose v2 (Docker Desktop, OrbStack, or Colima)
- **GNU `make`** and **`curl`**
- **Python 3.12+** (only needed for native runs, `make doctor`, `pytest`, and `harness eval`)
- A **GitHub App** (registered once by the operator) and an **HTTPS webhook forwarder** (`smee.io`, `cloudflared`, or `ngrok`)
- An LLM key: **`GEMINI_API_KEY`** (covers chat, tasks, and 1536-dim embeddings with one key), **`OPENAI_API_KEY`** (covers Codex chat, tasks, and 1536-dim embeddings with one key), or **`ANTHROPIC_API_KEY`** + an OpenAI-compatible embeddings key

## Full stack: `make up`

### 1. Configure `.env` and secrets

```sh
make env    # creates deploy/docker-compose/.env and deploy/docker-compose/secrets/* placeholders
```

Edit `deploy/docker-compose/.env`:

```dotenv
HARNESS_WEBHOOK_SECRET=<openssl rand -hex 32>
HARNESS_ADMIN_TOKEN=<openssl rand -hex 32>
HARNESS_GITHUB_APP_ID=<numeric app id>
HARNESS_GITHUB_APP_SLUG=<app slug>

HARNESS_REVIEW_MODE=shadow        # or 'live' once ready
HARNESS_TASK_ENABLED=true         # required for issue -> PR tasks
HARNESS_SPEND_DEFAULT_CEILING_USD=10

# Provider choice: 'gemini', 'openai', or 'anthropic'
HARNESS_LLM_PROVIDER=gemini
GEMINI_API_KEY=<your-gemini-key>
# Optional overrides (split coding runner vs frontier review):
HARNESS_AGENT_RUNNER=gemini
HARNESS_AGENT_MODEL=gemini-4-hydrogen
HARNESS_REVIEW_MODEL=gemini-4-neon
HARNESS_SUMMARY_MODEL=gemini-3.5-flash-lite
# Optional partial pricing calibration (merges onto defaults):
# HARNESS_PRICING={"gemini-4-neon":{"input":3.00,"cached_input":0.15,"output":15.00}}
# Or for OpenAI Codex:
# HARNESS_LLM_PROVIDER=openai
# OPENAI_API_KEY=<your-openai-key>

# Match group id of /var/run/docker.sock inside the container
# (Docker Desktop / OrbStack is often 0 or 991; check with: stat -c %g /var/run/docker.sock)
DOCKER_GID=991
```

Place your GitHub App private key at `deploy/docker-compose/secrets/github-app.pem` (if using `HARNESS_LLM_PROVIDER=anthropic`, also place an OpenAI-compatible embeddings key at `deploy/docker-compose/secrets/embedding-api-key`).

### 2. Build and start

```sh
make sandbox-image   # builds pg-swe-harness/sandbox:dev (Python, Node, Go, Rust, Java + claude/codex/gemini CLIs)
make up              # starts postgres, migrations, api (:8080), portal (:3000), worker, gateway (:8090), egress-proxy (:3128)
make status          # checks GET /admin/status using HARNESS_ADMIN_TOKEN
make logs S=worker   # follow logs for one service (omit S for all)
```

| Service | Address | Role |
|---|---|---|
| `postgres` (`pgvector:pg17`) | `127.0.0.1:5432` | Relational state, HNSW vectors, `jobs` queue |
| `api` | `127.0.0.1:8080` | Webhooks, `/admin/*`, `/auth/*`, `/api/portal/*`, `/task-runs/*`, `/healthz`, `/readyz` |
| `portal` | `127.0.0.1:3000` | Tenant Portal web UI (nginx + React SPA, proxies `/api/*` and `/auth/*` to `api`) |
| `worker` | internal | Claims jobs; runs Code, Wiki, Review, and Task Orchestrator |
| `gateway` | `harness-sandbox:8090` | Proxies sandbox LLM calls with key injection and spend metering |
| `egress-proxy` | `harness-sandbox:3128` | Allowlisted outbound HTTP/`CONNECT` proxy for sandboxes |

## Tenant Portal (`http://localhost:3000`)

`make up` automatically builds and starts the `portal` service on `http://localhost:3000`.

- **Local Operator Token login (default):** open `http://localhost:3000` and sign in with `HARNESS_ADMIN_TOKEN` from `deploy/docker-compose/.env`.
- **GitHub OAuth login (optional):** create a GitHub OAuth App (or enable OAuth on the GitHub App) with callback URL `http://localhost:3000/auth/github/callback` and Setup/Post-install URL `http://localhost:3000/auth/github/install-callback`, then set `HARNESS_GITHUB_OAUTH_CLIENT_ID` and `HARNESS_GITHUB_OAUTH_CLIENT_SECRET` in `.env`.
- **Native UI dev:** run `make api` and `make portal` to hot-reload Vite on `:3000` against the local API on `:8080`.

## Onboarding without a UI

Two distinct roles exist: the **operator** sets up the GitHub App and harness once; **repo owners** only install the App and assign issues.

1. **Operator (once):** create the GitHub App with permissions/events from [deploy/github-app-manifest.json](../deploy/github-app-manifest.json) (leave **Callback URL** blank, keep **Workflows** at *No access*, mark **Public** if other users will install it). Point **Webhook URL** at an HTTPS forwarder (`npx smee-client --url https://smee.io/<channel> --target http://localhost:8080/webhooks/github`), save the `.pem` to `deploy/docker-compose/secrets/github-app.pem`, start `make up`, and verify with `make doctor`.
2. **Repo owner:** install the App via `https://github.com/apps/<your-app-slug>/installations/new` and pick their repositories. GitHub sends `installation.created` to populate Postgres and queue `repo_backfill`.
3. **Operator (enable repo):** run `make status` (or `make doctor`) to get the `installation_id` and enable reviews/tasks:
   ```sh
   set -a; source deploy/docker-compose/.env; set +a
   curl -X PUT -H "Authorization: Bearer $HARNESS_ADMIN_TOKEN" -H 'Content-Type: application/json' \
     -d '{"review": {"mode": "live"}, "task": {"enabled_repos": ["owner/repo"], "max_usd_per_run": 5}}' \
     http://localhost:8080/admin/installations/<installation_id>/settings
   ```
   To retry dead `repo_backfill` jobs (e.g. after fixing credentials) so `GEMINI.md` / `CLAUDE.md` include `Related files` hints:
   ```sh
   curl -X POST -H "Authorization: Bearer $HARNESS_ADMIN_TOKEN" \
     "http://localhost:8080/admin/jobs/retry-dead?kind=repo_backfill"
   ```
4. **Assign & watch tasks:** label an issue `agent:ready`, comment `/agent`, or move an issue to **`Agent Ready`** in GitHub Projects v2. Watch progress via GitHub comments, `make logs S=worker`, `docker logs -f harness-run-<run_id>`, or `GET /admin/tasks/<task_id>?installation_id=<id>`.

## Repo `.agentharness/config.yml`

Target repositories can add `.agentharness/config.yml` with quiet, scoped `test_commands` and `lint_commands` so verification output stays concise and low-token:

```yaml
# Rust example
test_commands:
  - cargo test --quiet
lint_commands:
  - cargo clippy --quiet --all-targets -- -D warnings
```

```yaml
# Python example
test_commands:
  - python -m pytest -q
lint_commands:
  - ruff check .
```

## Make targets

| Target | Does |
|---|---|
| `make env` | Create `deploy/docker-compose/.env` and `secrets/` placeholders (never overwrites) |
| `make sandbox-image` | Build `pg-swe-harness/sandbox:dev` |
| `make up` / `make down` | Start / stop the Compose stack (keeps Postgres volume) |
| `make restart` / `make clean` | Recreate stack / stop and drop Postgres volume |
| `make logs [S=service]` | Tail container logs |
| `make status` | Query `GET /admin/status` |
| `make doctor` | Verify GitHub App and installation permissions/events (`harness doctor github`) |
| `make install` | Create `.venv` and install `.[dev]` |
| `make db`, `make migrate`, `make api`, `make worker`, `make gateway`, `make egress-proxy`, `make portal` | Run Postgres in Docker and Python/Portal processes natively |
| `make check` / `make test` / `make test-unit` | Ruff lint + full Postgres tests (`:5433`) / unit tests only |
| `make eval-guardrails` / `make eval-review` / `make eval-tasks` | Run deterministic guardrail suite / model-backed review & task evals |

## Troubleshooting

- **`InvalidKeyError: Could not parse the provided public key` in worker logs:** `deploy/docker-compose/secrets/github-app.pem` is empty or invalid. Paste the downloaded GitHub App `.pem` there and run `make up`.
- **`httpx.ConnectError: [Errno 13] Permission denied` on Docker socket:** `DOCKER_GID` in `.env` does not match `/var/run/docker.sock` inside the worker container. Check `docker exec pg-swe-harness-worker-1 ls -ln /var/run/docker.sock`, set `DOCKER_GID=<gid>`, and run `make up`.
- **`make status` shows `"installations": []`:** the App was installed before `make up` + `smee-client` were running. Go to **GitHub App → Advanced → Recent Deliveries** and **Redeliver** the `installation` delivery.
- **`gh webhook forward` rejects with `401` or is ignored:** `gh webhook forward` only forwards repo webhooks (missing App HMAC signature and `installation.id`). Use `smee.io`, `cloudflared`, or `ngrok` on the GitHub App's **Webhook URL** instead.
- **Gemini `429` (`limit: 0`) or `402` (`prepayment credits are depleted`):** AI Studio keys stay on the Free Tier until Cloud Billing is linked to that project at https://aistudio.google.com/apikey (or Google AI Pro monthly credits are claimed and linked with a prepay balance).
- **Changes to `.env` not picked up:** run `docker compose -f deploy/docker-compose/docker-compose.yml up -d --force-recreate` (or `make restart`).
