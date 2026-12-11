"""API server: webhook intake, probes and the operator API (spec.md §4.1, §10)."""

from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from harness import intake
from harness.api.admin import router as admin_router
from harness.config import Settings, get_settings
from harness.db.pool import api_pool
from harness.github.webhooks import verify_signature

log = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    pool = api_pool(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await pool.open()
        try:
            yield
        finally:
            await pool.close()

    app = FastAPI(title="pg-swe-harness", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.settings = settings
    app.state.pool = pool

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
    return app
