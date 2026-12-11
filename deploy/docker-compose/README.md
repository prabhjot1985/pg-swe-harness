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
  `GET /admin/wiki/candidates`.

## Review path (M1)

The worker needs the GitHub App key (`secrets/github-app.pem`), an embeddings key
(`secrets/embedding-api-key`, OpenAI-compatible `/v1/embeddings`) and `ANTHROPIC_API_KEY`.
The App needs `pull_requests: write`, `contents: read` and `checks: write`
(for the `harness/review` check run), and should subscribe to `pull_request`,
`pull_request_review_thread` and `pull_request_review_comment`.

Reviews start in **shadow** mode: every PR is reviewed and recorded (`reviews.is_shadow`)
but nothing is posted. Promote one tenant at a time once the shadow results look right:

```sh
curl -X PUT -H "Authorization: Bearer $HARNESS_ADMIN_TOKEN" -H 'Content-Type: application/json' \
  -d '{"review": {"mode": "live"}}' http://localhost:8080/admin/installations/<id>/settings
```

## Tests

```sh
docker run -d --name harness-test-pg -p 5433:5432 -e POSTGRES_USER=harness \
  -e POSTGRES_PASSWORD=harness -e POSTGRES_DB=harness_test pgvector/pgvector:pg17
pip install -e ".[dev]"
HARNESS_TEST_DATABASE_URL=postgresql://harness:harness@localhost:5433/harness_test pytest
```

Database tests are skipped when `HARNESS_TEST_DATABASE_URL` is unset. They drop and recreate the
`public` schema, so point them at a disposable database only.
