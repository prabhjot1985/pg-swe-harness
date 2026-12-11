"""Sandbox callback endpoints (task-orchestrator/spec.md §5.6), served by the API.

Authenticated by the run token: its sha256 is compared in constant time with
``task_runs.run_token_hash``. Calls are accepted only while the run is ``starting`` or
``running`` and before ``deadline_at``; ``complete`` is idempotent once ``reporting``.
A run that is no longer active answers 409, which tells the sandbox to stop.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import logging
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Request
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from harness.jobs import queue
from harness.tasks.spec import TaskRunResult

log = logging.getLogger(__name__)

router = APIRouter(prefix="/task-runs")
JSON_OVERHEAD = 256 * 1024


async def _auth(conn, request: Request, run_id: int, *, lock: bool = True) -> dict:
    header = request.headers.get("Authorization", "")
    token = header.removeprefix("Bearer ") if header.startswith("Bearer ") else ""
    cur = await conn.execute(
        f"SELECT r.*, t.repo_id FROM task_runs r JOIN tasks t ON t.id = r.task_id"
        f" WHERE r.id = %s {'FOR UPDATE OF r' if lock else ''}", (run_id,))
    run = await cur.fetchone()
    given = hashlib.sha256(token.encode()).hexdigest()
    if run is None or not token or not hmac.compare_digest(given, run["run_token_hash"]):
        raise HTTPException(401, "unauthorized")
    return run


def _active(run: dict) -> bool:
    return run["status"] in ("starting", "running") and datetime.now(UTC) < run["deadline_at"]


def _require_active(run: dict) -> None:
    if not _active(run):
        raise HTTPException(409, f"run is {run['status']}")


@router.post("/{run_id}/started")
async def started(request: Request, run_id: int) -> dict:
    async with request.app.state.pool.connection() as conn, conn.transaction():
        run = await _auth(conn, request, run_id)
        _require_active(run)
        if run["status"] == "starting":
            await conn.execute("UPDATE task_runs SET status = 'running', started_at = now(),"
                               " last_heartbeat_at = now() WHERE id = %s", (run_id,))
    return run["run_spec"]


@router.post("/{run_id}/heartbeat")
async def heartbeat(request: Request, run_id: int) -> dict:
    async with request.app.state.pool.connection() as conn, conn.transaction():
        run = await _auth(conn, request, run_id)
        _require_active(run)
        await conn.execute("UPDATE task_runs SET last_heartbeat_at = now() WHERE id = %s",
                           (run_id,))
    return {"status": run["status"]}


@router.post("/{run_id}/git-token")
async def git_token(request: Request, run_id: int) -> dict:
    """A fresh read-only token for the run's one repository (§5.3)."""
    async with request.app.state.pool.connection() as conn, conn.transaction():
        run = await _auth(conn, request, run_id, lock=False)
        _require_active(run)
        cur = await conn.execute(
            "SELECT r.full_name, i.github_api_url FROM repositories r JOIN installations i"
            " ON i.id = r.installation_id WHERE r.id = %s", (run["repo_id"],))
        repo = await cur.fetchone()
    app = getattr(request.app.state, "github_app", None)
    if app is None:
        raise HTTPException(503, "GitHub App credentials are not configured on the API")
    token, expires = await app.scoped_token(run["installation_id"], repo["github_api_url"],
                                            repository=repo["full_name"],
                                            permissions={"contents": "read"})
    return {"token": token, "expires_at": expires.isoformat()}


@router.post("/{run_id}/complete")
async def complete(request: Request, run_id: int) -> dict:
    raw = await request.body()
    async with request.app.state.pool.connection() as conn, conn.transaction():
        run = await _auth(conn, request, run_id)
        if run["status"] == "reporting":
            return {"status": "reporting"}  # repeated call: nothing changes
        _require_active(run)
        max_patch = int(run["run_spec"].get("max_patch_bytes", 10 << 20))
        if len(raw) > max_patch * 4 // 3 + JSON_OVERHEAD:
            raise HTTPException(413, "payload too large")
        try:
            body = json.loads(raw)
            bundle_b64 = body.pop("bundle_b64", None)
            result = TaskRunResult.model_validate(body)
            patch = base64.b64decode(bundle_b64, validate=True) if bundle_b64 else None
        except (ValueError, ValidationError, binascii.Error, AttributeError) as exc:
            raise HTTPException(422, f"invalid result: {str(exc)[:200]}") from None
        if patch is not None and len(patch) > max_patch:
            raise HTTPException(413, "patch exceeds max_patch_bytes")
        if run["failure_reason"] == "budget_exceeded" and result.exit_reason != "completed":
            result.exit_reason = "budget_exceeded"
        stored = result.model_dump(mode="json", exclude={"log_excerpt"})
        await conn.execute(
            """
            UPDATE task_runs SET status = 'reporting', patch = %s, result = %s,
                   verification = %s, log_excerpt = %s, runner_version = %s
            WHERE id = %s
            """,
            (patch, Jsonb(stored), Jsonb({"sandbox": stored["verification"]}),
             result.log_excerpt, result.runner_version or "unknown", run_id))
        await queue.enqueue(conn, installation_id=run["installation_id"], kind="task_finalize",
                            payload={"run_id": run_id})
    log.info("task run reported", extra={"run_id": run_id, "exit_reason": result.exit_reason,
                                         "patch_bytes": len(patch or b"")})
    return {"status": "reporting"}
