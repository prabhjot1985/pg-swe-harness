# Local stack

Brings up Postgres + pgvector, runs migrations, then starts the API (port 8080) and one worker.

```sh
cp deploy/docker-compose/env.example deploy/docker-compose/.env   # set the secrets
docker compose -f deploy/docker-compose/docker-compose.yml up --build
```

- Webhooks: `POST http://localhost:8080/webhooks/github` (signed with `HARNESS_WEBHOOK_SECRET`).
  For a sandbox GitHub App, forward deliveries with a tunnel such as `smee.io` or `gh webhook forward`.
- Probes: `GET /healthz`, `GET /readyz`.
- Operator API: `Authorization: Bearer $HARNESS_ADMIN_TOKEN` on `/admin/status`, `/admin/jobs`,
  `/admin/jobs/{id}/retry`, `/admin/spend`, `PUT /admin/installations/{id}/settings`,
  `POST /admin/reviews/rerun`, `GET/POST /admin/wiki/rules`, `PATCH /admin/wiki/rules/{id}`,
  `GET /admin/wiki/candidates`, `GET /admin/reviews/shadow`,
  `PUT /admin/reviews/{id}/findings/{finding_id}/label`, `GET /admin/reviews/shadow/report`.

## Review path (M1)

The worker needs the GitHub App key (`secrets/github-app.pem`) and a model provider key:
set `HARNESS_LLM_PROVIDER=anthropic` with `ANTHROPIC_API_KEY` + `secrets/embedding-api-key`,
`HARNESS_LLM_PROVIDER=gemini` with `GEMINI_API_KEY` (covers chat, embeddings, and the
`gemini` runner with one key), **or** `HARNESS_LLM_PROVIDER=openai` with `OPENAI_API_KEY`
(covers Codex chat/review, embeddings, and the `codex` runner with one key).
The App needs `metadata: read`, `contents: read`, `pull_requests: write` and `checks: write`
(for the `harness/review` check run), and must subscribe to `pull_request`,
`pull_request_review_comment`, `pull_request_review_thread` and `repository`.
[`../github-app-manifest.json`](../github-app-manifest.json) has exactly that grant: use
it to [register the App from a manifest](https://docs.github.com/apps/sharing-github-apps/registering-a-github-app-from-a-manifest)
after filling in the two URLs. Then check the App and every installation:

```sh
harness doctor github            # --installation-id N for one; --api-url for GHES
```

An installation keeps its old grant until the account owner accepts a permission change,
so `doctor` can pass for the App and still fail for an installation.

### Shadow week, then go live

Reviews start in **shadow** mode: every PR is reviewed and recorded (`reviews.is_shadow`)
but nothing is posted. Run shadow on two repositories for a week and label what the
reviewer would have said:

```sh
H="Authorization: Bearer $HARNESS_ADMIN_TOKEN"
# reviews with findings still to label (each finding carries its title and body)
curl -H "$H" 'http://localhost:8080/admin/reviews/shadow?installation_id=<id>&unlabeled=true'
# verdict: valid | invalid | nit
curl -X PUT -H "$H" -H 'Content-Type: application/json' -d '{"verdict": "valid"}' \
  http://localhost:8080/admin/reviews/<review_id>/findings/<finding_id>/label
# precision per review config, cost, findings per review, and go-live blockers
curl -H "$H" 'http://localhost:8080/admin/reviews/shadow/report?installation_id=<id>'
```

The report calls a tenant `ready` when its current config's shadow reviews span
`HARNESS_SHADOW_MIN_DAYS` (7), at least `HARNESS_SHADOW_MIN_LABELED` (30) findings are
labelled, and precision (`valid / labelled`, nits count against it) is at least
`HARNESS_SHADOW_PRECISION_TARGET` (0.75). Then promote that tenant:

```sh
curl -X PUT -H "$H" -H 'Content-Type: application/json' \
  -d '{"review": {"mode": "live"}}' http://localhost:8080/admin/installations/<id>/settings
```

## Task path (M2)

An issue labelled `agent:ready` (or a `/agent` comment from someone with write access)
becomes a draft PR on `agent/<n>-<slug>`. The worker launches one sandbox container per
run; the sandbox clones with a read-only token, runs Claude Code (or Codex) and the
repo's tests, and returns a git bundle that the worker checks (forbidden paths, size,
secrets) before pushing and opening the PR. Review findings and failing CI on that PR
start further iterations, up to `max_iterations`.

1. **App grant.** Tasks need `contents: write`, `issues: write` and
   `organization_projects: write` (Projects v2), and the `issues`, `issue_comment`,
   `check_suite` and `projects_v2_item` events. The manifest has them; run
   `harness doctor github` again after each installation accepts the new grant. The App
   must **not** have `workflows: write`: `.github/workflows/**` is forbidden anyway, and
   `doctor` fails if the grant is there.
2. **Sandbox image.** Build it once (Python, Node, Go and Rust toolchains plus the
   Claude Code and Codex CLIs; pin versions with `--build-arg CLAUDE_CODE_VERSION=...`):

   ```sh
   docker compose -f deploy/docker-compose/docker-compose.yml --profile sandbox-image build
   ```

3. **Docker access.** The worker starts sandboxes through `/var/run/docker.sock`. Set
   `DOCKER_GID` in `.env` to the socket's group (`stat -c %g /var/run/docker.sock` on
   Linux; `0` on Docker Desktop). Anything with the socket is root on the host: run
   the worker on a host that is only for the harness.
4. **Turn it on.** Set `HARNESS_TASK_ENABLED=true`, restart, and enable repositories per
   tenant (tasks are off for every repo until listed):

   ```sh
   curl -X PUT -H "$H" -H 'Content-Type: application/json' \
     -d '{"task": {"enabled_repos": ["acme/widgets"], "max_usd_per_run": 3}}' \
     http://localhost:8080/admin/installations/<id>/settings
   ```

   `{"agent": {"runner": "codex", "model": "gpt-5.3-codex"}}` or `{"agent": {"runner": "gemini", "model": "gemini-2.5-pro"}}` switches the runner. Per-tenant
   values can only tighten the deployment's `HARNESS_TASK_*` caps.

Sandboxes sit on the internal `harness-sandbox` network. They reach the API (callbacks),
the `gateway` (LLM calls: it holds the provider key, meters each call against the run's
budget and caps output tokens), and the `egress-proxy`, which only lets through the
package registries and GitHub (extend with `task.egress_allowlist`).
Nothing else, including the cloud metadata address, is reachable.

Operator view and the kill switch:

```sh
curl -H "$H" 'http://localhost:8080/admin/tasks?installation_id=<id>&status=running'
curl -H "$H" 'http://localhost:8080/admin/tasks/<task_id>?installation_id=<id>'   # with runs
curl -X POST -H "$H" 'http://localhost:8080/admin/tasks/<task_id>/cancel?installation_id=<id>'
```

A cancelled task's sandbox is stopped by the reaper within a minute. Commenting
`/agent stop` on the issue does the same. For Fargate instead of Docker set
`HARNESS_SANDBOX_PROVIDER=fargate` and the `HARNESS_SANDBOX_FARGATE_*` settings
(`pip install -e ".[aws]"`).

## Tests

```sh
docker run -d --name harness-test-pg -p 5433:5432 -e POSTGRES_USER=harness \
  -e POSTGRES_PASSWORD=harness -e POSTGRES_DB=harness_test pgvector/pgvector:pg17
pip install -e ".[dev]"
HARNESS_TEST_DATABASE_URL=postgresql://harness:harness@localhost:5433/harness_test pytest
```

Database tests are skipped when `HARNESS_TEST_DATABASE_URL` is unset. They drop and recreate the
`public` schema, so point them at a disposable database only.
