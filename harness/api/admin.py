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
from harness.jobs import queue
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
    mode: Literal["live", "shadow"] | None = None
    model: str | None = None
    prompt_version: str | None = None
    token_budget: int | None = Field(None, ge=1000, le=200_000)
    max_inline_comments: int | None = Field(None, ge=1, le=25)
    post_when_clean: bool | None = None
    include_drafts: bool | None = None


class SummaryOverrides(_Strict):
    model: str | None = None


class PruneOverrides(_Strict):
    patterns: list[Annotated[str, Field(min_length=1, max_length=200)]] | None = Field(
        None, max_length=100)  # extends the defaults; cannot remove them


class DeliveryOverrides(_Strict):
    block_severity: Literal["medium", "high"] | None = None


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
    summary: SummaryOverrides | None = None
    prune: PruneOverrides | None = None
    delivery: DeliveryOverrides | None = None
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
    for label, model in (("review.model", body.review and body.review.model),
                         ("summary.model", body.summary and body.summary.model)):
        if model is not None and model not in settings.pricing:
            raise HTTPException(422, f"{label} must be a priced model: {sorted(settings.pricing)}")
    if body.review and body.review.prompt_version is not None:
        from harness.agents.review.prompt import PROMPTS

        if body.review.prompt_version not in PROMPTS:
            raise HTTPException(422, f"unknown review.prompt_version; known: {sorted(PROMPTS)}")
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


# ---------------------------------------------------------------------------
# Reviews (§10)
# ---------------------------------------------------------------------------

class RerunRequest(_Strict):
    installation_id: int
    repo_id: int
    pr_number: int


@router.post("/reviews/rerun")
async def rerun_review(request: Request, op: Op, body: RerunRequest) -> dict:
    """Force a review of the PR's current head; it supersedes the existing review."""
    async with _pool(request).connection() as conn, conn.transaction():
        cur = await conn.execute(
            "SELECT p.id, p.head_sha, p.base_sha, p.status, r.is_active FROM pull_requests p"
            " JOIN repositories r ON r.id = p.repo_id WHERE p.installation_id = %s"
            " AND p.repo_id = %s AND p.pr_number = %s",
            (body.installation_id, body.repo_id, body.pr_number))
        pr = await cur.fetchone()
        if pr is None:
            raise HTTPException(404, "pull request not found")
        if pr["status"] == "closed" or not pr["is_active"]:
            raise HTTPException(409, "pull request is closed or its repository is inactive")
        await conn.execute("UPDATE pull_requests SET status = 'pending', error = NULL"
                           " WHERE id = %s", (pr["id"],))
        job_id = await queue.enqueue(
            conn, installation_id=body.installation_id, kind="review",
            payload={"repo_id": body.repo_id, "pr_number": body.pr_number,
                     "pull_request_id": pr["id"], "head_sha": pr["head_sha"],
                     "base_sha": pr["base_sha"], "force": True})
    audit("review.rerun", actor=op.actor, installation_id=body.installation_id,
          request_id=op.request_id, repo_id=body.repo_id, pr_number=body.pr_number)
    return {"job_id": job_id, "head_sha": pr["head_sha"]}


# ---------------------------------------------------------------------------
# Wiki rules (wiki-agent/spec.md §5.3)
# ---------------------------------------------------------------------------

RuleStatus = Literal["active", "superseded", "deprecated"]


@router.get("/wiki/rules")
async def list_rules(request: Request, op: Op, installation_id: int,
                     repo_id: int | None = None, status: RuleStatus | None = "active",
                     flagged: bool = False,
                     limit: Annotated[int, Query(ge=1, le=1000)] = 200) -> dict:
    min_conf = request.app.state.settings.wiki_min_confidence
    clauses, params = ["installation_id = %s"], [installation_id]
    if repo_id is not None:
        clauses.append("repo_id = %s")
        params.append(repo_id)
    if status is not None:
        clauses.append("status = %s")
        params.append(status)
    if flagged:  # manual rules that feedback would have deprecated (§5.3)
        clauses.append("source_type = 'manual_doc' AND confidence < 0.35")
    params.append(limit)
    async with _pool(request).connection() as conn:
        cur = await conn.execute(
            f"""SELECT id, repo_id, source_type, source_pr_number, topic_category,
                       rule_description, status, status_reason, superseded_by,
                       reinforcement_count, confidence, embedding_model, last_reinforced_at,
                       created_at, confidence >= %s AS injected
                FROM agent_wiki_knowledge WHERE {' AND '.join(clauses)}
                ORDER BY id LIMIT %s""",
            [min_conf, *params])
        return {"rules": await cur.fetchall()}


class SeedRule(_Strict):
    installation_id: int
    repo_id: int | None = None  # null: org-wide
    topic_category: str = Field(min_length=1, max_length=100)
    rule_description: str = Field(min_length=1, max_length=280)


@router.post("/wiki/rules")
async def seed_rule(request: Request, op: Op, body: SeedRule) -> dict:
    """Seed a rule from CONTRIBUTING.md, an ADR or a style guide (``manual_doc``, 0.95).

    The API does no model work: the rule is stored unembedded and a ``wiki_reembed``
    job embeds it. Until then it is not injected (the embedding-model filter).
    """
    from harness.agents.wiki.agent import rule_hash

    h = rule_hash(body.rule_description)
    async with _pool(request).connection() as conn, conn.transaction():
        cur = await conn.execute(
            "SELECT id FROM agent_wiki_knowledge WHERE installation_id = %s"
            " AND COALESCE(repo_id, 0) = COALESCE(%s, 0) AND rule_hash = %s AND status = 'active'",
            (body.installation_id, body.repo_id, h))
        existing = await cur.fetchone()
        if existing:
            await conn.execute(
                "UPDATE agent_wiki_knowledge SET source_type = 'manual_doc',"
                " confidence = GREATEST(confidence, 0.95), updated_at = now() WHERE id = %s",
                (existing["id"],))
            rule_id = existing["id"]
        else:
            cur = await conn.execute(
                "INSERT INTO agent_wiki_knowledge (installation_id, repo_id, source_type,"
                " topic_category, rule_description, rule_hash, confidence, embedding_model)"
                " VALUES (%s, %s, 'manual_doc', %s, %s, %s, 0.95, 'pending') RETURNING id",
                (body.installation_id, body.repo_id, body.topic_category.lower(),
                 body.rule_description, h))
            rule_id = (await cur.fetchone())["id"]
            await queue.enqueue(conn, installation_id=body.installation_id, kind="wiki_reembed",
                                payload={})
    audit("wiki.seed", actor=op.actor, installation_id=body.installation_id,
          request_id=op.request_id, rule_id=rule_id)
    return {"rule_id": rule_id}


class RulePatch(_Strict):
    installation_id: int
    action: Literal["deprecate", "promote"]


@router.patch("/wiki/rules/{rule_id}")
async def patch_rule(request: Request, op: Op, rule_id: int, body: RulePatch) -> dict:
    from harness.agents.wiki.agent import promote_rule

    async with _pool(request).connection() as conn, conn.transaction():
        if body.action == "deprecate":
            cur = await conn.execute(
                "UPDATE agent_wiki_knowledge SET status = 'deprecated', status_reason = 'operator',"
                " updated_at = now() WHERE id = %s AND installation_id = %s AND status = 'active'",
                (rule_id, body.installation_id))
            ok = cur.rowcount == 1
        else:
            ok = await promote_rule(conn, installation_id=body.installation_id, rule_id=rule_id)
    if not ok:
        raise HTTPException(404, "no active rule with that id (repo-scoped, for promote)")
    audit(f"wiki.{body.action}", actor=op.actor, installation_id=body.installation_id,
          request_id=op.request_id, rule_id=rule_id)
    return {"rule_id": rule_id, "action": body.action}


@router.get("/wiki/candidates")
async def wiki_candidates(request: Request, op: Op, installation_id: int) -> dict:
    """Conflict candidates (repo rules contradicting an org rule) and promotion candidates
    (equivalent repo rules in two or more repositories)."""
    from harness.agents.wiki.agent import promotion_candidates

    async with _pool(request).connection() as conn:
        cur = await conn.execute(
            "SELECT id, repo_id, org_rule_id, topic_category, rule_description,"
            " source_pr_number, created_at FROM agent_wiki_candidates"
            " WHERE installation_id = %s AND status = 'open' ORDER BY id", (installation_id,))
        conflicts = await cur.fetchall()
        promotions = await promotion_candidates(conn, installation_id)
    return {"conflicts": conflicts, "promotions": promotions}
