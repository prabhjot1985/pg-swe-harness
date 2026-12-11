"""Authenticated operator API (spec.md §10). Every call is audited."""

from __future__ import annotations

import hmac
import uuid
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from harness import spend, tenant_settings
from harness.log import audit

router = APIRouter(prefix="/admin")


class Operator(BaseModel):
    actor: str
    request_id: str


async def operator(request: Request) -> Operator:
    settings = request.app.state.settings
    expected = settings.admin_token.get_secret_value()
    if not expected:
        raise HTTPException(503, "operator API disabled: HARNESS_ADMIN_TOKEN is not set")
    header = request.headers.get("Authorization", "")
    token = header.removeprefix("Bearer ") if header.startswith("Bearer ") else ""
    if not hmac.compare_digest(token.encode(), expected.encode()):
        raise HTTPException(401, "unauthorized")
    op = Operator(actor="operator",
                  request_id=request.headers.get("X-Request-Id") or uuid.uuid4().hex)
    audit(f"admin {request.method} {request.url.path}", actor=op.actor,
          request_id=op.request_id)
    return op


Op = Annotated[Operator, Depends(operator)]


def _pool(request: Request):
    return request.app.state.pool


# ---------------------------------------------------------------------------
# Status and spend
# ---------------------------------------------------------------------------

@router.get("/status")
async def status(request: Request, op: Op) -> dict:
    settings = request.app.state.settings
    month = spend.month_start()
    async with _pool(request).connection() as conn:
        cur = await conn.execute(
            """
            SELECT i.id, i.account_login, i.status, i.settings, i.rate_limit_reset_at,
                   i.last_webhook_at, COALESCE(u.spend_usd, 0) AS spend_usd
            FROM installations i
            LEFT JOIN installation_usage_monthly u ON u.installation_id = i.id AND u.month = %s
            ORDER BY i.id
            """,
            (month,),
        )
        installs = await cur.fetchall()
        jobs = await (await conn.execute(
            "SELECT installation_id, status, count(*) AS n FROM jobs"
            " GROUP BY installation_id, status")).fetchall()
        prs = await (await conn.execute(
            "SELECT installation_id, status, count(*) AS n FROM pull_requests"
            " WHERE status IN ('failed', 'skipped') GROUP BY installation_id, status")).fetchall()
        repos = await (await conn.execute(
            "SELECT installation_id, id, full_name, is_active, embedding_status"
            " FROM repositories ORDER BY installation_id, full_name")).fetchall()

    out = []
    for i in installs:
        iid = i["id"]
        ceiling = tenant_settings.effective_ceiling_usd(settings, i["settings"])
        out.append({
            "installation_id": iid,
            "account_login": i["account_login"],
            "status": i["status"],
            "rate_limit_reset_at": i["rate_limit_reset_at"],
            "last_webhook_at": i["last_webhook_at"],
            "queue": {r["status"]: r["n"] for r in jobs if r["installation_id"] == iid},
            "pull_requests": {r["status"]: r["n"] for r in prs if r["installation_id"] == iid},
            "spend": {"month": month, "spend_usd": i["spend_usd"], "ceiling_usd": ceiling},
            "repositories": [
                {"id": r["id"], "full_name": r["full_name"], "is_active": r["is_active"],
                 "embedding_status": r["embedding_status"]}
                for r in repos if r["installation_id"] == iid
            ],
        })
    return {"installations": out}


@router.get("/spend")
async def spend_report(request: Request, op: Op,
                       month: Annotated[date | None, Query()] = None) -> dict:
    settings = request.app.state.settings
    month = spend.month_start() if month is None else month.replace(day=1)
    async with _pool(request).connection() as conn:
        cur = await conn.execute(
            """
            SELECT i.id AS installation_id, i.account_login, i.settings,
                   COALESCE(u.input_tokens, 0) AS input_tokens,
                   COALESCE(u.cached_input_tokens, 0) AS cached_input_tokens,
                   COALESCE(u.output_tokens, 0) AS output_tokens,
                   COALESCE(u.embedding_tokens, 0) AS embedding_tokens,
                   COALESCE(u.spend_usd, 0) AS spend_usd,
                   u.ceiling_notified_at
            FROM installations i
            LEFT JOIN installation_usage_monthly u ON u.installation_id = i.id AND u.month = %s
            ORDER BY i.id
            """,
            (month,),
        )
        rows = await cur.fetchall()
    result = []
    for r in rows:
        ceiling = tenant_settings.effective_ceiling_usd(settings, r.pop("settings"))
        result.append({**r, "ceiling_usd": ceiling,
                       "over_ceiling": Decimal(r["spend_usd"]) >= ceiling})
    return {"month": month, "installations": result}


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------

JobStatus = Literal["pending", "running", "done", "dead"]


@router.get("/jobs")
async def list_jobs(request: Request, op: Op,
                    status: JobStatus = "dead",
                    installation_id: int | None = None,
                    kind: str | None = None,
                    limit: Annotated[int, Query(ge=1, le=500)] = 100) -> dict:
    clauses, params = ["status = %s"], [status]
    if installation_id is not None:
        clauses.append("installation_id = %s")
        params.append(installation_id)
    if kind is not None:
        clauses.append("kind = %s")
        params.append(kind)
    params.append(limit)
    async with _pool(request).connection() as conn:
        cur = await conn.execute(
            f"""SELECT id, installation_id, kind, priority, serial_key, status, attempts,
                       max_attempts, run_at, locked_at, locked_by, last_error, finished_at,
                       created_at
                FROM jobs WHERE {' AND '.join(clauses)}
                ORDER BY created_at DESC LIMIT %s""",
            params,
        )
        return {"jobs": await cur.fetchall()}


@router.post("/jobs/{job_id}/retry")
async def retry_job(request: Request, op: Op, job_id: int) -> dict:
    async with _pool(request).connection() as conn, conn.transaction():
        cur = await conn.execute(
            "SELECT installation_id, serial_key, status FROM jobs WHERE id = %s FOR UPDATE",
            (job_id,),
        )
        job = await cur.fetchone()
        if job is None:
            raise HTTPException(404, "job not found")
        if job["status"] != "dead":
            raise HTTPException(409, f"job is {job['status']}, not dead")
        if job["serial_key"] is not None:
            cur = await conn.execute(
                "SELECT id FROM jobs WHERE serial_key = %s AND status = 'pending'",
                (job["serial_key"],),
            )
            other = await cur.fetchone()
            if other is not None:
                raise HTTPException(409, f"pending job {other['id']} already holds the key")
        await conn.execute(
            "UPDATE jobs SET status = 'pending', attempts = 0, run_at = now(),"
            " lock_token = NULL, locked_at = NULL, locked_by = NULL, finished_at = NULL"
            " WHERE id = %s",
            (job_id,),
        )
    audit("job.retry", actor=op.actor, installation_id=job["installation_id"],
          request_id=op.request_id, job_id=job_id)
    return {"id": job_id, "status": "pending"}


# ---------------------------------------------------------------------------
# Tenant settings (§9)
# ---------------------------------------------------------------------------

class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReviewOverrides(_Strict):
    token_budget: int | None = Field(None, ge=1000, le=200_000)
    max_inline_comments: int | None = Field(None, ge=1, le=25)
    post_when_clean: bool | None = None
    include_drafts: bool | None = None


class CodeOverrides(_Strict):
    context_k: int | None = Field(None, ge=1, le=10)
    backfill_max_files: int | None = Field(None, ge=1, le=20_000)


class WikiOverrides(_Strict):
    org_rules_k: int | None = Field(None, ge=0, le=15)
    repo_rules_k: int | None = Field(None, ge=0, le=15)
    min_confidence: float | None = Field(None, ge=0.30, le=0.90)


class SecurityOverrides(_Strict):
    allow_fork_prs: bool | None = None


class SpendOverrides(_Strict):
    ceiling_usd: Decimal | None = Field(None, ge=0)


class QueueOverrides(_Strict):
    max_concurrent_per_install: int | None = Field(None, ge=1, le=50)


class TenantSettings(_Strict):
    review: ReviewOverrides | None = None
    code: CodeOverrides | None = None
    wiki: WikiOverrides | None = None
    security: SecurityOverrides | None = None
    spend: SpendOverrides | None = None
    queue: QueueOverrides | None = None


@router.put("/installations/{installation_id}/settings")
async def put_settings(request: Request, op: Op, installation_id: int,
                       body: TenantSettings) -> dict:
    settings = request.app.state.settings
    if body.spend and body.spend.ceiling_usd is not None \
            and body.spend.ceiling_usd > settings.spend_max_ceiling_usd:
        raise HTTPException(422, f"spend.ceiling_usd exceeds the deployment maximum "
                                 f"({settings.spend_max_ceiling_usd})")
    overrides = body.model_dump(mode="json", exclude_none=True)
    async with _pool(request).connection() as conn, conn.transaction():
        cur = await conn.execute(
            "UPDATE installations SET settings = %s, updated_at = now()"
            " WHERE id = %s RETURNING settings",
            (Jsonb(overrides), installation_id),
        )
        row = await cur.fetchone()
    if row is None:
        raise HTTPException(404, "installation not found")
    audit("installation.settings", actor=op.actor, installation_id=installation_id,
          request_id=op.request_id, keys=sorted(overrides))
    return {"installation_id": installation_id, "settings": row["settings"]}
