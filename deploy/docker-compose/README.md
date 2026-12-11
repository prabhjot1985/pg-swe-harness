# Local stack

Brings up Postgres + pgvector, runs migrations, then starts the API (port 8080) and one worker.

```sh
cp deploy/docker-compose/.env.example deploy/docker-compose/.env   # set the secrets
docker compose -f deploy/docker-compose/docker-compose.yml up --build
```

- Webhooks: `POST http://localhost:8080/webhooks/github` (signed with `HARNESS_WEBHOOK_SECRET`).
  For a sandbox GitHub App, forward deliveries with a tunnel such as `smee.io` or `gh webhook forward`.
- Probes: `GET /healthz`, `GET /readyz`.
- Operator API: `Authorization: Bearer $HARNESS_ADMIN_TOKEN` on `/admin/status`, `/admin/jobs`,
  `/admin/jobs/{id}/retry`, `/admin/spend`, `PUT /admin/installations/{id}/settings`.

## Tests

```sh
docker run -d --name harness-test-pg -p 5433:5432 -e POSTGRES_USER=harness \
  -e POSTGRES_PASSWORD=harness -e POSTGRES_DB=harness_test pgvector/pgvector:pg17
pip install -e ".[dev]"
HARNESS_TEST_DATABASE_URL=postgresql://harness:harness@localhost:5433/harness_test pytest
```

Database tests are skipped when `HARNESS_TEST_DATABASE_URL` is unset. They drop and recreate the
`public` schema, so point them at a disposable database only.
