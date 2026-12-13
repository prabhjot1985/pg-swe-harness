"""API server: webhook intake, probes and the operator API (spec.md §4.1, §10)."""

from __future__ import annotations

import json
import logging
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from harness import intake
from harness.api.admin import router as admin_router
from harness.api.auth import router as auth_router
from harness.api.portal import router as portal_router
from harness.api.sse import TaskBroadcaster
from harness.config import Settings, get_settings
from harness.db.pool import api_pool
from harness.github.webhooks import verify_signature
from harness.tasks.callbacks import router as task_runs_router

log = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    pool = api_pool(settings)

    broadcaster = TaskBroadcaster(settings.database_url)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await pool.open()
        await broadcaster.start()
        try:
            yield
        finally:
            await broadcaster.stop()
            if getattr(app.state, "_owns_oauth_http_client", False) \
                    and app.state.oauth_http_client is not None:
                await app.state.oauth_http_client.aclose()
            await pool.close()

    app = FastAPI(title="pg-swe-harness", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.settings = settings
    app.state.pool = pool
    app.state.task_broadcaster = broadcaster
    app.state.oauth_http_client = None
    app.state.github_app = None  # mints read-only tokens for sandboxes (task-runs/git-token)

    @app.middleware("http")
    async def attach_request_id(request: Request, call_next) -> Response:
        req_id = request.headers.get("X-Request-Id") or uuid.uuid4().hex
        request.state.request_id = req_id
        response = await call_next(request)
        response.headers.setdefault("X-Request-Id", req_id)
        return response
    if settings.github_app_id and settings.github_private_key_path:
        from pathlib import Path

        from harness.github.app import GitHubApp

        app.state.github_app = GitHubApp(settings.github_app_id,
                                         Path(settings.github_private_key_path).read_text())

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz() -> Response:
        try:
            async with pool.connection(timeout=2) as conn:
                await conn.execute("SELECT 1")
        except Exception:
            log.warning("readiness check failed")
            return JSONResponse({"status": "unavailable"}, status_code=503)
        return JSONResponse({"status": "ok"})

    @app.post("/webhooks/github")
    async def github_webhook(request: Request) -> Response:
        body = await request.body()
        secrets = [settings.webhook_secret.get_secret_value()]
        if settings.webhook_secret_previous is not None:
            secrets.append(settings.webhook_secret_previous.get_secret_value())
        if not verify_signature(body, request.headers.get("X-Hub-Signature-256"), secrets):
            return JSONResponse({"error": "invalid signature"}, status_code=401)

        event = request.headers.get("X-GitHub-Event")
        delivery_id = request.headers.get("X-GitHub-Delivery")
        if not event or not delivery_id:
            return JSONResponse({"error": "missing event headers"}, status_code=400)
        try:
            payload = json.loads(body)
        except ValueError:
            return JSONResponse({"error": "invalid json"}, status_code=400)

        installation_id = (payload.get("installation") or {}).get("id")
        async with pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                "INSERT INTO webhook_deliveries (source, delivery_id, installation_id, event)"
                " VALUES ('github', %s, %s, %s) ON CONFLICT DO NOTHING RETURNING 1",
                (delivery_id, installation_id, event),
            )
            if await cur.fetchone() is None:
                outcome = "duplicate"
            else:
                outcome = await intake.apply_event(conn, settings, event=event,
                                                   payload=payload, delivery_id=delivery_id)
        log.info("webhook", extra={"event": event, "action": payload.get("action"),
                                   "delivery_id": delivery_id,
                                   "installation_id": installation_id, "outcome": outcome})
        return JSONResponse({"outcome": outcome})

    app.include_router(admin_router)
    app.include_router(auth_router)
    app.include_router(portal_router)
    app.include_router(task_runs_router)
    return app
