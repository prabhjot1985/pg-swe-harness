"""LLM gateway (task-orchestrator/spec.md §5.4).

Sandboxes call it with their run token as the API key. The gateway maps the token to
the run, injects the real provider key (which never enters a sandbox), meters every
call onto ``task_runs``, ``tasks`` and the monthly ledger, and refuses further calls once
the run's budget or the tenant's ceiling is reached. Each request's output tokens are
capped to what the remaining budget can pay for, so one in-flight request overshoots by
at most its input cost.

Routes (base URLs the runners are given):

* ``/anthropic/v1/messages`` (+ ``count_tokens``, ``models``): ``ANTHROPIC_BASE_URL``
* ``/openai/v1/responses`` and ``/openai/v1/chat/completions``: ``OPENAI_BASE_URL``
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from harness import spend
from harness.config import Settings, get_settings
from harness.db.pool import api_pool
from harness.spend import UnpricedModel, Usage

log = logging.getLogger(__name__)

PASS_HEADERS = ("anthropic-version", "anthropic-beta", "content-type", "openai-beta")


@dataclass
class Admitted:
    run_id: int
    task_id: int
    installation_id: int
    remaining_usd: Decimal


def _key(path: str | None, env: str) -> str:
    if path:
        return Path(path).read_text().strip()
    return os.environ.get(env, "")


def _error(status: int, provider: str, message: str) -> JSONResponse:
    if provider == "anthropic":
        kind = {401: "authentication_error", 403: "permission_error",
                400: "invalid_request_error"}.get(status, "api_error")
        return JSONResponse({"type": "error", "error": {"type": kind, "message": message}},
                            status_code=status)
    return JSONResponse({"error": {"message": message, "type": "invalid_request_error",
                                   "code": "harness_" + str(status)}}, status_code=status)


def _token(request: Request) -> str:
    key = request.headers.get("x-api-key")
    if key:
        return key
    auth = request.headers.get("Authorization", "")
    return auth.removeprefix("Bearer ") if auth.startswith("Bearer ") else ""


def usage_anthropic(u: dict[str, Any]) -> Usage:
    read = int(u.get("cache_read_input_tokens") or 0)
    created = int(u.get("cache_creation_input_tokens") or 0)
    return Usage(input_tokens=int(u.get("input_tokens") or 0) + read + created,
                 cached_input_tokens=read, output_tokens=int(u.get("output_tokens") or 0))


def usage_openai(u: dict[str, Any]) -> Usage:
    inp = int(u.get("input_tokens") or u.get("prompt_tokens") or 0)
    details = u.get("input_tokens_details") or u.get("prompt_tokens_details") or {}
    out = int(u.get("output_tokens") or u.get("completion_tokens") or 0)
    return Usage(input_tokens=inp, cached_input_tokens=int(details.get("cached_tokens") or 0),
                 output_tokens=out)


class Gateway:
    def __init__(self, settings: Settings, pool, client: httpx.AsyncClient):
        self.settings, self.pool, self.client = settings, pool, client
        self.anthropic_key = _key(settings.gateway_anthropic_key_path, "ANTHROPIC_API_KEY")
        self.openai_key = _key(settings.gateway_openai_key_path, "OPENAI_API_KEY")

    async def admit(self, token: str) -> Admitted | str:
        if not token:
            return "missing run token"
        digest = hashlib.sha256(token.encode()).hexdigest()
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT id, task_id, installation_id, status, deadline_at, budget_usd,"
                " cost_usd, failure_reason FROM task_runs WHERE run_token_hash = %s",
                (digest,))
            run = await cur.fetchone()
            if run is None:
                return "unknown run token"
            if run["status"] not in ("starting", "running") or \
                    datetime.now(UTC) >= run["deadline_at"]:
                return "run is not active"
            status = await spend.spend_status(conn, self.settings, run["installation_id"])
        remaining = min(Decimal(run["budget_usd"]) - Decimal(run["cost_usd"]),
                        status.ceiling_usd - status.spend_usd)
        if remaining <= 0 or run["failure_reason"] == "budget_exceeded":
            await self._mark_exceeded(run["id"])
            return "budget exceeded"
        return Admitted(run["id"], run["task_id"], run["installation_id"], remaining)

    async def _mark_exceeded(self, run_id: int) -> None:
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute(
                "UPDATE task_runs SET failure_reason = 'budget_exceeded' WHERE id = %s"
                " AND status IN ('starting', 'running')", (run_id,))

    def cap_output(self, run: Admitted, model: str, requested: int | None) -> int | None:
        """Output tokens the remaining budget can pay for (None: model unpriced)."""
        try:
            price = spend.price_for(self.settings, model)
        except UnpricedModel:
            return None
        if self.settings.agent_model_allowlist and model not in \
                self.settings.agent_model_allowlist:
            return None
        if price.output <= 0:
            return requested or 4096
        affordable = int(run.remaining_usd * Decimal(1_000_000) / price.output)
        return max(1, min(requested or affordable, affordable))

    async def meter(self, run: Admitted, model: str, usage: Usage) -> None:
        cost = await spend.record_usage(self.pool, self.settings,
                                        installation_id=run.installation_id, model=model,
                                        usage=usage)
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                """
                UPDATE task_runs SET cost_usd = cost_usd + %(c)s,
                  token_usage = jsonb_build_object(
                    'input', COALESCE((token_usage->>'input')::bigint, 0) + %(i)s,
                    'cached_input', COALESCE((token_usage->>'cached_input')::bigint, 0) + %(ci)s,
                    'output', COALESCE((token_usage->>'output')::bigint, 0) + %(o)s,
                    'calls', COALESCE((token_usage->>'calls')::bigint, 0) + 1)
                WHERE id = %(r)s RETURNING cost_usd, budget_usd
                """,
                {"c": cost, "i": usage.input_tokens, "ci": usage.cached_input_tokens,
                 "o": usage.output_tokens, "r": run.run_id})
            row = await cur.fetchone()
            await conn.execute("UPDATE tasks SET spend_usd = spend_usd + %s WHERE id = %s",
                               (cost, run.task_id))
            if row and row["cost_usd"] >= row["budget_usd"]:
                await conn.execute(
                    "UPDATE task_runs SET failure_reason = 'budget_exceeded' WHERE id = %s"
                    " AND status IN ('starting', 'running')", (run.run_id,))

    # -- proxying ------------------------------------------------------------

    async def forward(self, request: Request, *, provider: str, upstream_path: str,
                      metered: bool) -> Response:
        run = await self.admit(_token(request))
        if isinstance(run, str):
            return _error(401 if "token" in run else 403, provider, run)
        body: dict[str, Any] = {}
        raw = await request.body()
        if raw:
            try:
                body = json.loads(raw)
            except ValueError:
                return _error(400, provider, "invalid JSON")
        model = str(body.get("model") or "")
        stream = bool(body.get("stream"))
        if metered:
            cap_key = {"/v1/messages": "max_tokens", "/responses": "max_output_tokens",
                       "/chat/completions": "max_completion_tokens"}[upstream_path]
            requested = body.get(cap_key) or body.get("max_tokens")
            cap = self.cap_output(run, model, requested)
            if cap is None:
                return _error(400, provider, f"model {model!r} is not allowed")
            body[cap_key] = cap
            if upstream_path == "/chat/completions":
                body.pop("max_tokens", None)
                if stream:
                    body["stream_options"] = {**(body.get("stream_options") or {}),
                                              "include_usage": True}
        if provider == "anthropic":
            url = self.settings.gateway_anthropic_url.rstrip("/") + upstream_path
            headers = {"x-api-key": self.anthropic_key}
        else:
            url = self.settings.gateway_openai_url.rstrip("/") + upstream_path
            headers = {"Authorization": f"Bearer {self.openai_key}"}
        for h in PASS_HEADERS:
            if h in request.headers:
                headers[h] = request.headers[h]
        headers.setdefault("content-type", "application/json")
        method = request.method
        content = json.dumps(body).encode() if raw else None

        if not stream:
            resp = await self.client.request(method, url, content=content, headers=headers,
                                             params=dict(request.query_params))
            if metered and resp.status_code < 400:
                try:
                    data = resp.json()
                    usage = data.get("usage") or {}
                    u = usage_anthropic(usage) if provider == "anthropic" else usage_openai(
                        usage)
                    await self.meter(run, data.get("model") or model, u)
                except ValueError:
                    log.warning("gateway: unparsable upstream body")
            return Response(resp.content, status_code=resp.status_code,
                            media_type=resp.headers.get("content-type"))

        req = self.client.build_request(method, url, content=content, headers=headers)
        resp = await self.client.send(req, stream=True)
        if resp.status_code >= 400:
            data = await resp.aread()
            await resp.aclose()
            return Response(data, status_code=resp.status_code,
                            media_type=resp.headers.get("content-type"))
        return StreamingResponse(self._relay(resp, run, provider, model),
                                 status_code=resp.status_code,
                                 media_type=resp.headers.get("content-type",
                                                             "text/event-stream"))

    async def _relay(self, resp: httpx.Response, run: Admitted, provider: str,
                     model: str) -> AsyncIterator[bytes]:
        """Pass SSE bytes through while reading usage from the events. Decoded bytes,
        because Content-Encoding is not forwarded."""
        usage: dict[str, int] = {}
        buffer = b""
        try:
            async for chunk in resp.aiter_bytes():
                yield chunk
                buffer += chunk
                *lines, buffer = buffer.split(b"\n")
                for line in lines:
                    if not line.startswith(b"data:"):
                        continue
                    try:
                        event = json.loads(line[5:].strip() or b"null")
                    except ValueError:
                        continue
                    if isinstance(event, dict):
                        _collect_usage(provider, event, usage)
        finally:
            await resp.aclose()
            if usage:
                u = usage_anthropic(usage) if provider == "anthropic" else usage_openai(usage)
                await self.meter(run, usage.pop("_model", None) or model, u)


def _collect_usage(provider: str, event: dict, usage: dict) -> None:
    if provider == "anthropic":
        if event.get("type") == "message_start":
            msg = event.get("message") or {}
            usage.update(msg.get("usage") or {})
            usage["_model"] = msg.get("model")
        elif event.get("type") == "message_delta":
            usage.update({k: v for k, v in (event.get("usage") or {}).items() if v is not None})
        return
    if event.get("type") == "response.completed":  # Responses API
        response = event.get("response") or {}
        usage.update(response.get("usage") or {})
        usage["_model"] = response.get("model")
    elif event.get("usage"):  # Chat Completions with include_usage
        usage.update(event["usage"])
        usage["_model"] = event.get("model")


def create_gateway(settings: Settings | None = None, *, pool=None,
                   client: httpx.AsyncClient | None = None) -> FastAPI:
    settings = settings or get_settings()
    pool = pool or api_pool(settings)
    client = client or httpx.AsyncClient(timeout=settings.gateway_timeout_s)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await pool.open()
        try:
            yield
        finally:
            await pool.close()
            await client.aclose()

    app = FastAPI(title="pg-swe-harness gateway", lifespan=lifespan, docs_url=None,
                  redoc_url=None)
    gw = Gateway(settings, pool, client)
    app.state.gateway = gw

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"status": "ok"}

    @app.post("/anthropic/v1/messages")
    async def messages(request: Request) -> Response:
        return await gw.forward(request, provider="anthropic", upstream_path="/v1/messages",
                                metered=True)

    @app.post("/anthropic/v1/messages/count_tokens")
    async def count_tokens(request: Request) -> Response:
        return await gw.forward(request, provider="anthropic",
                                upstream_path="/v1/messages/count_tokens", metered=False)

    @app.get("/anthropic/v1/models")
    async def models(request: Request) -> Response:
        return await gw.forward(request, provider="anthropic", upstream_path="/v1/models",
                                metered=False)

    @app.post("/openai/v1/responses")
    async def responses(request: Request) -> Response:
        return await gw.forward(request, provider="openai", upstream_path="/responses",
                                metered=True)

    @app.post("/openai/v1/chat/completions")
    async def chat(request: Request) -> Response:
        return await gw.forward(request, provider="openai", upstream_path="/chat/completions",
                                metered=True)

    return app
