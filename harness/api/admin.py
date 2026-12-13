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
        emb_counts = {
            (r["installation_id"], r["repo_id"]): int(r["n"])
            for r in await (await conn.execute(
                "SELECT installation_id, repo_id, count(*) AS n"
                " FROM agent_code_embeddings GROUP BY installation_id, repo_id"
            )).fetchall()
        }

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
                 "embedding_status": r["embedding_status"],
                 "embeddings_count": emb_counts.get((iid, r["id"]), 0)}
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


async def retry_job_in_db(conn, job_id: int, *, installation_id: int | None = None) -> dict:
    clauses = ["id = %s"]
    params: list = [job_id]
    if installation_id is not None:
        clauses.append("installation_id = %s")
        params.append(installation_id)
    cur = await conn.execute(
        f"SELECT installation_id, serial_key, status FROM jobs"
        f" WHERE {' AND '.join(clauses)} FOR UPDATE",
        params,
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
        " lock_token = NULL, locked_at = NULL, locked_by = NULL,"
        " last_error = NULL, finished_at = NULL WHERE id = %s",
        (job_id,),
    )
    return job


@router.post("/jobs/retry-dead")
async def retry_dead_jobs(
    request: Request,
    op: Op,
    installation_id: int | None = None,
    kind: str | None = None,
    repo_id: int | None = None,
) -> dict:
    clauses: list[str] = ["status = 'dead'"]
    params: list = []
    if installation_id is not None:
        clauses.append("installation_id = %s")
        params.append(installation_id)
    if kind is not None:
        clauses.append("kind = %s")
        params.append(kind)
    if repo_id is not None:
        clauses.append("payload->>'repo_id' = %s")
        params.append(str(repo_id))
    where_sql = " AND ".join(clauses)
    retried_ids: list[int] = []
    async with _pool(request).connection() as conn, conn.transaction():
        rows = await (
            await conn.execute(
                f"SELECT id, installation_id, serial_key FROM jobs"
                f" WHERE {where_sql} ORDER BY id FOR UPDATE",
                params,
            )
        ).fetchall()
        pending_keys: set[tuple[int, str]] = set()
        if any(r["serial_key"] for r in rows):
            cur = await conn.execute(
                "SELECT installation_id, serial_key FROM jobs"
                " WHERE status = 'pending' AND serial_key IS NOT NULL"
            )
            pending_keys = {(r["installation_id"], r["serial_key"]) for r in await cur.fetchall()}
        for r in rows:
            skey = r["serial_key"]
            if skey is not None:
                key = (r["installation_id"], skey)
                if key in pending_keys:
                    continue
                pending_keys.add(key)
            await conn.execute(
                "UPDATE jobs SET status = 'pending', attempts = 0, run_at = now(),"
                " lock_token = NULL, locked_at = NULL, locked_by = NULL,"
                " last_error = NULL, finished_at = NULL WHERE id = %s",
                (r["id"],),
            )
            retried_ids.append(r["id"])
    audit("job.retry_dead", actor=op.actor, installation_id=installation_id,
          request_id=op.request_id, kind=kind, repo_id=repo_id, retried=len(retried_ids))
    return {"retried": len(retried_ids), "job_ids": retried_ids}


@router.post("/jobs/{job_id}/retry")
async def retry_job(request: Request, op: Op, job_id: int) -> dict:
    async with _pool(request).connection() as conn, conn.transaction():
        job = await retry_job_in_db(conn, job_id)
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


class AgentRunnerOverrides(_Strict):
    runner: str | None = None
    model: str | None = None
    max_turns: int | None = Field(None, ge=1, le=500)
    thinking_budget: int | None = Field(None, ge=0, le=64_000)


class RepoOverrides(_Strict):
    review_mode: Literal["live", "shadow"] | None = None
    review_model: str | None = None
    summary_model: str | None = None
    agent_runner: str | None = None
    agent_model: str | None = None
    agent_max_turns: int | None = Field(None, ge=1, le=500)
    thinking_budget: int | None = Field(None, ge=0, le=64_000)
    max_usd_per_run: Decimal | None = Field(None, gt=0)


class TaskOverrides(_Strict):
    enabled_repos: list[Annotated[str, Field(min_length=1, max_length=200)]] | None = Field(
        None, max_length=500)  # full names, or ["*"]
    trigger_label: str | None = Field(None, min_length=1, max_length=50)
    project_ready_status: str | None = Field(None, min_length=1, max_length=100)
    min_trigger_permission: Literal["triage", "write", "maintain", "admin"] | None = None
    code_context_k: int | None = Field(None, ge=1, le=20)
    sandbox_size: Literal["small", "medium", "large"] | None = None
    sandbox_disk_gib: int | None = Field(None, ge=10, le=200)
    setup_timeout_s: int | None = Field(None, ge=30)
    max_wall_clock_s: int | None = Field(None, ge=300)
    max_usd_per_run: Decimal | None = Field(None, gt=0)
    max_iterations: int | None = Field(None, ge=1, le=5)
    in_run_test_retries: int | None = Field(None, ge=0, le=2)
    autofix_min_severity: Literal["low", "medium", "high", "critical"] | None = None
    autofix_ci: bool | None = None
    forbidden_paths: list[Annotated[str, Field(min_length=1, max_length=200)]] | None = Field(
        None, max_length=100)  # extends the defaults
    max_changed_files: int | None = Field(None, ge=1)
    max_changed_lines: int | None = Field(None, ge=1)
    egress_allowlist: list[Annotated[str, Field(min_length=1, max_length=253)]] | None = Field(
        None, max_length=100)  # extends the defaults
    max_concurrent_sandboxes_per_install: int | None = Field(None, ge=1, le=20)
    keep_transcripts: bool | None = None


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
    agent: AgentRunnerOverrides | None = None
    task: TaskOverrides | None = None
    repos: dict[Annotated[str, Field(min_length=1, max_length=200)], RepoOverrides] | None = None


def validate_tenant_settings(settings, body: TenantSettings) -> None:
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
    if body.agent and body.agent.runner is not None \
            and body.agent.runner not in settings.agent_runner_allowlist:
        raise HTTPException(422, f"agent.runner must be one of {settings.agent_runner_allowlist}")
    if body.agent and body.agent.model is not None and (
            body.agent.model not in settings.pricing or (
                settings.agent_model_allowlist
                and body.agent.model not in settings.agent_model_allowlist)):
        raise HTTPException(422, "agent.model must be a priced, allowed model")
    for repo_name, repo_cfg in (body.repos or {}).items():
        for label, model in (("review_model", repo_cfg.review_model),
                             ("summary_model", repo_cfg.summary_model)):
            if model is not None and model not in settings.pricing:
                raise HTTPException(
                    422, f"repos.{repo_name}.{label} must be a priced model: "
                         f"{sorted(settings.pricing)}")
        if repo_cfg.agent_runner is not None \
                and repo_cfg.agent_runner not in settings.agent_runner_allowlist:
            raise HTTPException(
                422, f"repos.{repo_name}.agent_runner must be one of "
                     f"{settings.agent_runner_allowlist}")
        if repo_cfg.agent_model is not None and (
                repo_cfg.agent_model not in settings.pricing or (
                    settings.agent_model_allowlist
                    and repo_cfg.agent_model not in settings.agent_model_allowlist)):
            raise HTTPException(
                422, f"repos.{repo_name}.agent_model must be a priced, allowed model")


@router.put("/installations/{installation_id}/settings")
async def put_settings(request: Request, op: Op, installation_id: int,
                       body: TenantSettings) -> dict:
    settings = request.app.state.settings
    validate_tenant_settings(settings, body)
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


async def rerun_review_in_db(conn, *, installation_id: int, repo_id: int,
                              pr_number: int) -> dict:
    cur = await conn.execute(
        "SELECT p.id, p.head_sha, p.base_sha, p.status, r.is_active FROM pull_requests p"
        " JOIN repositories r ON r.id = p.repo_id WHERE p.installation_id = %s"
        " AND p.repo_id = %s AND p.pr_number = %s",
        (installation_id, repo_id, pr_number))
    pr = await cur.fetchone()
    if pr is None:
        raise HTTPException(404, "pull request not found")
    if pr["status"] == "closed" or not pr["is_active"]:
        raise HTTPException(409, "pull request is closed or its repository is inactive")
    await conn.execute("UPDATE pull_requests SET status = 'pending', error = NULL"
                       " WHERE id = %s", (pr["id"],))
    job_id = await queue.enqueue(
        conn, installation_id=installation_id, kind="review",
        payload={"repo_id": repo_id, "pr_number": pr_number,
                 "pull_request_id": pr["id"], "head_sha": pr["head_sha"],
                 "base_sha": pr["base_sha"], "force": True})
    return {"job_id": job_id, "head_sha": pr["head_sha"]}


@router.post("/reviews/rerun")
async def rerun_review(request: Request, op: Op, body: RerunRequest) -> dict:
    """Force a review of the PR's current head; it supersedes the existing review."""
    async with _pool(request).connection() as conn, conn.transaction():
        out = await rerun_review_in_db(
            conn, installation_id=body.installation_id, repo_id=body.repo_id,
            pr_number=body.pr_number)
    audit("review.rerun", actor=op.actor, installation_id=body.installation_id,
          request_id=op.request_id, repo_id=body.repo_id, pr_number=body.pr_number)
    return out


# ---------------------------------------------------------------------------
# Wiki rules (wiki-agent/spec.md §5.3)
# ---------------------------------------------------------------------------

RuleStatus = Literal["active", "superseded", "deprecated"]


async def list_rules_data(conn, *, min_conf: float, installation_id: int,
                          repo_id: int | None = None, status: RuleStatus | None = "active",
                          flagged: bool = False, q: str | None = None,
                          offset: int = 0, limit: int = 200) -> tuple[list[dict], int]:
    clauses, params = ["k.installation_id = %s"], [installation_id]
    if repo_id is not None:
        clauses.append("k.repo_id = %s")
        params.append(repo_id)
    if status is not None:
        clauses.append("k.status = %s")
        params.append(status)
    if flagged:  # manual rules that feedback would have deprecated (§5.3)
        clauses.append("k.source_type = 'manual_doc' AND k.confidence < 0.35")
    if q and q.strip():
        like = f"%{q.strip()}%"
        clauses.append("(k.rule_description ILIKE %s OR k.topic_category ILIKE %s)")
        params.extend([like, like])
    where_sql = " AND ".join(clauses)
    total = (
        await (
            await conn.execute(
                f"SELECT count(*) AS n FROM agent_wiki_knowledge k WHERE {where_sql}", params
            )
        ).fetchone()
    )["n"]
    cur = await conn.execute(
        f"""SELECT k.id, k.repo_id, r.full_name AS repo_full_name, k.source_type,
                   k.source_pr_number, k.topic_category, k.rule_description, k.status,
                   k.status_reason, k.superseded_by, k.reinforcement_count, k.confidence,
                   k.embedding_model, k.last_reinforced_at, k.created_at,
                   k.confidence >= %s AS injected
            FROM agent_wiki_knowledge k
            LEFT JOIN repositories r ON r.id = k.repo_id
            WHERE {where_sql}
            ORDER BY k.id DESC LIMIT %s OFFSET %s""",
        [min_conf, *params, limit, offset])
    return await cur.fetchall(), int(total)


@router.get("/wiki/rules")
async def list_rules(request: Request, op: Op, installation_id: int,
                     repo_id: int | None = None, status: RuleStatus | None = "active",
                     flagged: bool = False,
                     limit: Annotated[int, Query(ge=1, le=1000)] = 200) -> dict:
    min_conf = request.app.state.settings.wiki_min_confidence
    async with _pool(request).connection() as conn:
        rules, _ = await list_rules_data(conn, min_conf=min_conf, installation_id=installation_id,
                                         repo_id=repo_id, status=status, flagged=flagged,
                                         limit=limit)
    return {"rules": rules}


class SeedRule(_Strict):
    installation_id: int
    repo_id: int | None = None  # null: org-wide
    topic_category: str = Field(min_length=1, max_length=100)
    rule_description: str = Field(min_length=1, max_length=280)


async def seed_rule_in_db(conn, *, installation_id: int, repo_id: int | None,
                           topic_category: str, rule_description: str) -> int:
    from harness.agents.wiki.agent import rule_hash

    h = rule_hash(rule_description)
    cur = await conn.execute(
        "SELECT id FROM agent_wiki_knowledge WHERE installation_id = %s"
        " AND COALESCE(repo_id, 0) = COALESCE(%s, 0) AND rule_hash = %s AND status = 'active'",
        (installation_id, repo_id, h))
    existing = await cur.fetchone()
    if existing:
        await conn.execute(
            "UPDATE agent_wiki_knowledge SET source_type = 'manual_doc',"
            " confidence = GREATEST(confidence, 0.95), updated_at = now() WHERE id = %s",
            (existing["id"],))
        return existing["id"]
    cur = await conn.execute(
        "INSERT INTO agent_wiki_knowledge (installation_id, repo_id, source_type,"
        " topic_category, rule_description, rule_hash, confidence, embedding_model)"
        " VALUES (%s, %s, 'manual_doc', %s, %s, %s, 0.95, 'pending') RETURNING id",
        (installation_id, repo_id, topic_category.lower(), rule_description, h))
    rule_id = (await cur.fetchone())["id"]
    await queue.enqueue(conn, installation_id=installation_id, kind="wiki_reembed", payload={})
    return rule_id


@router.post("/wiki/rules")
async def seed_rule(request: Request, op: Op, body: SeedRule) -> dict:
    """Seed a rule from CONTRIBUTING.md, an ADR or a style guide (``manual_doc``, 0.95).

    The API does no model work: the rule is stored unembedded and a ``wiki_reembed``
    job embeds it. Until then it is not injected (the embedding-model filter).
    """
    async with _pool(request).connection() as conn, conn.transaction():
        rule_id = await seed_rule_in_db(
            conn, installation_id=body.installation_id, repo_id=body.repo_id,
            topic_category=body.topic_category, rule_description=body.rule_description)
    audit("wiki.seed", actor=op.actor, installation_id=body.installation_id,
          request_id=op.request_id, rule_id=rule_id)
    return {"rule_id": rule_id}


class RulePatch(_Strict):
    installation_id: int
    action: Literal["deprecate", "promote"]


async def patch_rule_in_db(conn, *, installation_id: int, rule_id: int,
                            action: Literal["deprecate", "promote"]) -> None:
    from harness.agents.wiki.agent import promote_rule

    if action == "deprecate":
        cur = await conn.execute(
            "UPDATE agent_wiki_knowledge SET status = 'deprecated', status_reason = 'operator',"
            " updated_at = now() WHERE id = %s AND installation_id = %s AND status = 'active'",
            (rule_id, installation_id))
        ok = cur.rowcount == 1
    else:
        ok = await promote_rule(conn, installation_id=installation_id, rule_id=rule_id)
    if not ok:
        raise HTTPException(404, "no active rule with that id (repo-scoped, for promote)")


@router.patch("/wiki/rules/{rule_id}")
async def patch_rule(request: Request, op: Op, rule_id: int, body: RulePatch) -> dict:
    async with _pool(request).connection() as conn, conn.transaction():
        await patch_rule_in_db(conn, installation_id=body.installation_id, rule_id=rule_id,
                               action=body.action)
    audit(f"wiki.{body.action}", actor=op.actor, installation_id=body.installation_id,
          request_id=op.request_id, rule_id=rule_id)
    return {"rule_id": rule_id, "action": body.action}


async def wiki_candidates_data(conn, installation_id: int) -> dict:
    from harness.agents.wiki.agent import promotion_candidates

    cur = await conn.execute(
        "SELECT c.id, c.repo_id, r.full_name AS repo_full_name, c.org_rule_id,"
        " k.rule_description AS org_rule_description,"
        " c.topic_category, c.rule_description, c.source_pr_number, c.created_at"
        " FROM agent_wiki_candidates c"
        " LEFT JOIN repositories r ON r.id = c.repo_id"
        " LEFT JOIN agent_wiki_knowledge k ON k.id = c.org_rule_id"
        " WHERE c.installation_id = %s AND c.status = 'open' ORDER BY c.id",
        (installation_id,))
    conflicts = await cur.fetchall()
    promotions = await promotion_candidates(conn, installation_id)
    return {"conflicts": conflicts, "promotions": promotions}


@router.get("/wiki/candidates")
async def wiki_candidates(request: Request, op: Op, installation_id: int) -> dict:
    """Conflict candidates (repo rules contradicting an org rule) and promotion candidates
    (equivalent repo rules in two or more repositories)."""
    async with _pool(request).connection() as conn:
        return await wiki_candidates_data(conn, installation_id)


# ---------------------------------------------------------------------------
# Shadow week: label shadow findings, then report precision (BUILD_PLAN M1)
# ---------------------------------------------------------------------------

Verdict = Literal["valid", "invalid", "nit"]


async def list_shadow_reviews_data(conn, *, installation_id: int, unlabeled: bool = False,
                                   limit: int = 50) -> list[dict]:
    cur = await conn.execute(
        """
        SELECT r.id AS review_id, r.head_sha, r.prompt_version, r.model, r.cost_usd,
               r.created_at, r.findings, p.pr_number, p.title, repo.full_name AS repo,
               COALESCE((SELECT jsonb_object_agg(l.finding_id, jsonb_build_object(
                             'verdict', l.verdict, 'note', l.note,
                             'labeled_by', l.labeled_by, 'labeled_at', l.labeled_at))
                         FROM finding_labels l WHERE l.review_id = r.id), '{}') AS labels
        FROM reviews r
        JOIN pull_requests p ON p.id = r.pull_request_id
        JOIN repositories repo ON repo.id = p.repo_id
        WHERE r.installation_id = %s AND r.is_shadow
          AND (NOT %s OR EXISTS (
               SELECT 1 FROM jsonb_array_elements(r.findings) f
               WHERE NOT EXISTS (SELECT 1 FROM finding_labels l WHERE l.review_id = r.id
                                 AND l.finding_id = f->>'finding_id')))
        ORDER BY r.id DESC LIMIT %s
        """,
        (installation_id, unlabeled, limit))
    rows = await cur.fetchall()
    out = []
    for r in rows:
        labels = r.pop("labels")
        r["findings"] = [{**f, "label": labels.get(f["finding_id"])} for f in r["findings"]]
        out.append(r)
    return out


@router.get("/reviews/shadow")
async def list_shadow_reviews(request: Request, op: Op, installation_id: int,
                              unlabeled: bool = False,
                              limit: Annotated[int, Query(ge=1, le=200)] = 50) -> dict:
    """Shadow reviews with their findings and any labels, newest first. With
    ``unlabeled``, only reviews that still have a finding without a label."""
    async with _pool(request).connection() as conn:
        out = await list_shadow_reviews_data(conn, installation_id=installation_id,
                                             unlabeled=unlabeled, limit=limit)
    return {"reviews": out}


class LabelRequest(_Strict):
    verdict: Verdict
    note: str | None = Field(None, max_length=1000)
    labeled_by: str | None = Field(None, min_length=1, max_length=100)


async def label_finding_in_db(conn, *, review_id: int, finding_id: str, verdict: Verdict,
                              note: str | None, labeled_by: str,
                              installation_id: int | None = None) -> int:
    clauses = ["id = %s", "findings @> %s"]
    params: list = [review_id, Jsonb([{"finding_id": finding_id}])]
    if installation_id is not None:
        clauses.append("installation_id = %s")
        params.append(installation_id)
    cur = await conn.execute(
        f"SELECT installation_id FROM reviews WHERE {' AND '.join(clauses)}", params)
    rv = await cur.fetchone()
    if rv is None:
        raise HTTPException(404, "no such finding in that review")
    await conn.execute(
        """
        INSERT INTO finding_labels (installation_id, review_id, finding_id, verdict, note,
                                    labeled_by)
        VALUES (%s, %s, %s, %s, %s, %s)
        ON CONFLICT (review_id, finding_id) DO UPDATE
          SET verdict = EXCLUDED.verdict, note = EXCLUDED.note,
              labeled_by = EXCLUDED.labeled_by, labeled_at = now()
        """,
        (rv["installation_id"], review_id, finding_id, verdict, note, labeled_by))
    return rv["installation_id"]


@router.put("/reviews/{review_id}/findings/{finding_id}/label")
async def label_finding(request: Request, op: Op, review_id: int, finding_id: str,
                        body: LabelRequest) -> dict:
    """Record (or change) an operator's verdict on one finding of a review."""
    async with _pool(request).connection() as conn, conn.transaction():
        iid = await label_finding_in_db(
            conn, review_id=review_id, finding_id=finding_id, verdict=body.verdict,
            note=body.note, labeled_by=body.labeled_by or op.actor)
    audit("review.label", actor=op.actor, installation_id=iid,
          request_id=op.request_id, review_id=review_id, finding_id=finding_id,
          verdict=body.verdict)
    return {"review_id": review_id, "finding_id": finding_id, "verdict": body.verdict}


def _ratio(num: int, den: int) -> float | None:
    return round(num / den, 4) if den else None


async def compute_shadow_report(conn, settings, installation_id: int) -> dict:
    cur = await conn.execute("SELECT settings FROM installations WHERE id = %s",
                             (installation_id,))
    inst = await cur.fetchone()
    if inst is None:
        raise HTTPException(404, "installation not found")
    cur = await conn.execute(
        """
        SELECT r.prompt_version, r.model,
               count(DISTINCT r.id) AS reviews,
               count(DISTINCT r.pull_request_id) AS pull_requests,
               min(r.created_at) AS first_at, max(r.created_at) AS last_at,
               COALESCE(sum(r.cost_usd), 0) AS cost_usd,
               COALESCE(sum(jsonb_array_length(r.findings)), 0) AS findings
        FROM reviews r WHERE r.installation_id = %s AND r.is_shadow
        GROUP BY r.prompt_version, r.model ORDER BY max(r.created_at) DESC
        """, (installation_id,))
    configs = await cur.fetchall()
    cur = await conn.execute(
        """
        SELECT r.prompt_version, r.model, l.verdict, f->>'category' AS category,
               count(*) AS n
        FROM finding_labels l
        JOIN reviews r ON r.id = l.review_id AND r.is_shadow
        JOIN LATERAL jsonb_array_elements(r.findings) f
             ON f->>'finding_id' = l.finding_id
        WHERE l.installation_id = %s
        GROUP BY r.prompt_version, r.model, l.verdict, f->>'category'
        """, (installation_id,))
    labels = await cur.fetchall()

    agent = tenant_settings.agent_settings(settings, inst["settings"] or {})
    out = []
    for c in configs:
        mine = [x for x in labels
                if (x["prompt_version"], x["model"]) == (c["prompt_version"], c["model"])]
        counts = {v: sum(x["n"] for x in mine if x["verdict"] == v)
                  for v in ("valid", "invalid", "nit")}
        labeled = sum(counts.values())
        by_category: dict[str, dict] = {}
        for x in mine:
            cat = by_category.setdefault(x["category"], {"valid": 0, "invalid": 0, "nit": 0})
            cat[x["verdict"]] += x["n"]
        for cat in by_category.values():
            cat["precision"] = _ratio(cat["valid"], cat["valid"] + cat["invalid"] + cat["nit"])
        days = (c["last_at"] - c["first_at"]).total_seconds() / 86400
        precision = _ratio(counts["valid"], labeled)
        blockers = []
        if days < settings.shadow_min_days:
            blockers.append(f"shadow reviews span {days:.1f} days < {settings.shadow_min_days}")
        if labeled < settings.shadow_min_labeled:
            blockers.append(f"{labeled} labelled findings < {settings.shadow_min_labeled}")
        if precision is None or precision < settings.shadow_precision_target:
            blockers.append(f"precision {precision} < {settings.shadow_precision_target}")
        out.append({
            "prompt_version": c["prompt_version"], "model": c["model"],
            "current": (c["prompt_version"], c["model"]) == (agent.prompt_version,
                                                            agent.review_model),
            "reviews": c["reviews"], "pull_requests": c["pull_requests"],
            "first_at": c["first_at"], "last_at": c["last_at"], "days": round(days, 2),
            "cost_usd": c["cost_usd"],
            "cost_per_review_usd": round(Decimal(c["cost_usd"]) / c["reviews"], 6),
            "findings": c["findings"],
            "findings_per_review": _ratio(c["findings"], c["reviews"]),
            "labeled": labeled, "label_coverage": _ratio(labeled, c["findings"]),
            **counts, "precision": precision, "by_category": by_category,
            "ready": not blockers, "blockers": blockers,
        })
    current = [c for c in out if c["current"]] or out
    return {"installation_id": installation_id, "review_mode": agent.review_mode,
            "targets": {"min_days": settings.shadow_min_days,
                        "min_labeled": settings.shadow_min_labeled,
                        "precision": settings.shadow_precision_target},
            "ready": bool(current) and all(c["ready"] for c in current),
            "configs": out}


@router.get("/reviews/shadow/report")
async def shadow_report(request: Request, op: Op, installation_id: int) -> dict:
    """Shadow-week summary per review config, and whether the tenant is ready to go live.

    Precision is ``valid / labelled`` (nits count against it: they are noise on a PR).
    Ready means the shadow reviews span ``shadow_min_days``, at least
    ``shadow_min_labeled`` findings are labelled, and precision meets the target, for the
    config the tenant currently resolves to (or every config, when none matches).
    """
    settings = request.app.state.settings
    async with _pool(request).connection() as conn:
        return await compute_shadow_report(conn, settings, installation_id)


# ---------------------------------------------------------------------------
# Tasks (task-orchestrator/spec.md §11, spec.md §10)
# ---------------------------------------------------------------------------

TaskStatus = Literal["queued", "running", "awaiting_review", "iterating", "pr_merged",
                     "pr_closed", "failed", "cancelled", "budget_exhausted"]


@router.get("/tasks")
async def list_tasks(request: Request, op: Op, installation_id: int,
                     status: TaskStatus | None = None,
                     limit: Annotated[int, Query(ge=1, le=500)] = 100) -> dict:
    clauses, params = ["t.installation_id = %s"], [installation_id]
    if status is not None:
        clauses.append("t.status = %s")
        params.append(status)
    params.append(limit)
    async with _pool(request).connection() as conn:
        cur = await conn.execute(
            f"""SELECT t.id, r.full_name AS repo, t.source, t.source_key, t.source_url,
                       t.requested_by, t.title, t.status, t.branch, t.pr_number, t.iterations,
                       t.spend_usd, t.last_error, t.created_at, t.updated_at
                FROM tasks t JOIN repositories r ON r.id = t.repo_id
                WHERE {' AND '.join(clauses)} ORDER BY t.id DESC LIMIT %s""", params)
        tasks = await cur.fetchall()
        cur = await conn.execute(
            """SELECT count(*) FILTER (WHERE status IN ('starting', 'running')) AS sandboxes,
                      count(*) FILTER (WHERE status = 'succeeded') AS succeeded,
                      count(*) FILTER (WHERE status IN ('failed', 'rejected', 'timed_out',
                                                        'budget_exceeded')) AS failed,
                      COALESCE(sum(cost_usd), 0) AS cost_usd
               FROM task_runs WHERE installation_id = %s""", (installation_id,))
        totals = await cur.fetchone()
    return {"tasks": tasks, "runs": totals}


@router.get("/tasks/{task_id}")
async def get_task(request: Request, op: Op, task_id: int, installation_id: int) -> dict:
    async with _pool(request).connection() as conn:
        cur = await conn.execute(
            "SELECT * FROM tasks WHERE id = %s AND installation_id = %s",
            (task_id, installation_id))
        task = await cur.fetchone()
        if task is None:
            raise HTTPException(404, "task not found")
        cur = await conn.execute(
            """SELECT id, iteration, attempt, trigger, runner, runner_version, model,
                      sandbox_provider, sandbox_ref, base_sha, start_sha, status,
                      failure_reason, deadline_at, last_heartbeat_at, result, verification,
                      token_usage, cost_usd, budget_usd, log_excerpt, started_at,
                      finished_at, created_at, octet_length(patch) AS patch_bytes
               FROM task_runs WHERE task_id = %s ORDER BY id""", (task_id,))
        runs = await cur.fetchall()
    task.pop("spec", None)  # untrusted issue text; read it from the tracker
    return {"task": task, "runs": runs}


@router.post("/tasks/{task_id}/cancel")
async def cancel_task(request: Request, op: Op, task_id: int, installation_id: int) -> dict:
    """Kill switch: cancel a task; the reaper terminates its sandbox within a minute."""
    from harness.tasks import intake as task_intake

    async with _pool(request).connection() as conn, conn.transaction():
        cur = await conn.execute(
            "SELECT * FROM tasks WHERE id = %s AND installation_id = %s FOR UPDATE",
            (task_id, installation_id))
        task = await cur.fetchone()
        if task is None:
            raise HTTPException(404, "task not found")
        outcome = await task_intake.cancel(conn, task, reason="operator")
    audit("task.cancel", actor=op.actor, installation_id=installation_id,
          request_id=op.request_id, task_id=task_id)
    return {"task_id": task_id, "outcome": outcome}
