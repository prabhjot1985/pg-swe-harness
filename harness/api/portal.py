"""Tenant-scoped Portal API and live SSE stream (M3)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from harness import secrets_store, spend, tenant_settings
from harness.api import admin as admin_api
from harness.api.auth import (
    PortalUser,
    Role,
    ScopedAdmin,
    ScopedLabeller,
    ScopedViewer,
    install_url_for,
    oauth_enabled,
    operator_login_enabled,
)
from harness.config import Settings
from harness.jobs import queue
from harness.tasks import intake as task_intake

router = APIRouter(prefix="/api/portal")


def _pool(request: Request):
    return request.app.state.pool


def _ratio(num: int, den: int) -> float | None:
    return round(num / den, 4) if den else None


def _run_token_breakdown(
    token_usage: dict[str, Any] | None, thinking_tokens: int
) -> dict[str, Any]:
    u = token_usage or {}
    inp = int(u.get("input") or 0)
    cached = int(u.get("cached_input") or 0)
    output = int(u.get("output") or 0)
    thinking = int(thinking_tokens or 0)
    calls = int(u.get("calls") or 0)
    uncached = max(inp - cached, 0)
    visible_output = max(output - thinking, 0)
    return {
        "input": inp,
        "cached_input": cached,
        "uncached_input": uncached,
        "output": output,
        "visible_output": visible_output,
        "thinking": thinking,
        "calls": calls,
        "cache_hit_rate": _ratio(cached, inp),
    }


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in patch.items():
        if v is None:
            out.pop(k, None)
        elif isinstance(v, dict) and isinstance(out.get(k), dict):
            merged = _deep_merge(out[k], v)
            if merged:
                out[k] = merged
            else:
                out.pop(k, None)
        elif isinstance(v, dict):
            cleaned = _deep_merge({}, v)
            if cleaned:
                out[k] = cleaned
        else:
            out[k] = v
    return out


def _effective_snapshot(settings: Settings, overrides: dict[str, Any]) -> dict[str, Any]:
    ag = tenant_settings.agent_settings(settings, overrides)
    ts = tenant_settings.task_settings(settings, overrides)
    return {
        "review_mode": ag.review_mode,
        "review_model": ag.review_model,
        "summary_model": ag.summary_model,
        "prompt_version": ag.prompt_version,
        "agent_runner": ts.runner,
        "agent_model": ts.model,
        "agent_max_turns": ts.max_turns,
        "agent_thinking_budget": ts.thinking_budget,
        "task_enabled_repos": list(ts.enabled_repos),
        "task_max_usd_per_run": ts.max_usd_per_run,
        "task_max_iterations": ts.max_iterations,
        "task_autofix_min_severity": ts.autofix_min_severity,
        "task_autofix_ci": ts.autofix_ci,
        "spend_ceiling_usd": tenant_settings.effective_ceiling_usd(settings, overrides),
    }


# ---------------------------------------------------------------------------
# Public config & installation list
# ---------------------------------------------------------------------------

@router.get("/config")
async def portal_config(request: Request) -> dict[str, Any]:
    s: Settings = request.app.state.settings
    pricing = {
        name: {
            "input": p.input,
            "cached_input": p.cached_input,
            "output": p.output,
            "embedding": p.embedding,
        }
        for name, p in sorted(s.pricing.items())
    }
    chat_models = sorted(
        name for name, p in s.pricing.items() if p.input > 0 or p.output > 0
    )
    return {
        "oauth_enabled": oauth_enabled(s),
        "operator_login_enabled": operator_login_enabled(s),
        "github_app_slug": s.github_app_slug,
        "install_url": install_url_for(s),
        "available_models": chat_models,
        "available_runners": list(s.agent_runner_allowlist),
        "pricing": pricing,
        "defaults": {
            "review_mode": s.review_mode,
            "review_model": s.review_model,
            "summary_model": s.summary_model,
            "agent_runner": s.agent_runner,
            "agent_model": s.agent_model,
            "agent_max_turns": s.agent_max_turns,
            "agent_thinking_budget": s.agent_thinking_budget,
            "task_max_usd_per_run": s.task_max_usd_per_run,
            "task_max_iterations": s.task_max_iterations,
            "spend_default_ceiling_usd": s.spend_default_ceiling_usd,
            "spend_max_ceiling_usd": s.spend_max_ceiling_usd,
        },
    }


@router.get("/installations")
async def list_installations(request: Request, actor: PortalUser) -> dict[str, Any]:
    s: Settings = request.app.state.settings
    month = spend.month_start()
    async with _pool(request).connection() as conn:
        if actor.is_operator:
            cur = await conn.execute(
                """
                SELECT i.id, i.account_login, i.account_type, i.status, i.settings,
                       i.last_webhook_at, COALESCE(u.spend_usd, 0) AS spend_usd,
                       'admin'::text AS role
                FROM installations i
                LEFT JOIN installation_usage_monthly u
                       ON u.installation_id = i.id AND u.month = %s
                ORDER BY i.id
                """,
                (month,),
            )
        else:
            cur = await conn.execute(
                """
                SELECT i.id, i.account_login, i.account_type, i.status, i.settings,
                       i.last_webhook_at, COALESCE(u.spend_usd, 0) AS spend_usd,
                       CASE WHEN i.id = ANY(%s) THEN 'admin' ELSE m.role END AS role
                FROM installations i
                LEFT JOIN installation_usage_monthly u
                       ON u.installation_id = i.id AND u.month = %s
                LEFT JOIN installation_members m
                       ON m.installation_id = i.id AND lower(m.github_login) = lower(%s)
                WHERE i.id = ANY(%s) OR m.github_login IS NOT NULL
                ORDER BY i.id
                """,
                (list(actor.installation_ids), month, actor.login, list(actor.installation_ids)),
            )
        installs = await cur.fetchall()
        iids = [i["id"] for i in installs]
        if not iids:
            return {"installations": []}
        repo_counts = {
            r["installation_id"]: r["n"]
            for r in await (
                await conn.execute(
                    "SELECT installation_id, count(*) AS n FROM repositories"
                    " WHERE installation_id = ANY(%s) GROUP BY installation_id",
                    (iids,),
                )
            ).fetchall()
        }
        sandbox_counts = {
            r["installation_id"]: r["n"]
            for r in await (
                await conn.execute(
                    "SELECT installation_id, count(*) AS n FROM task_runs"
                    " WHERE installation_id = ANY(%s) AND status IN ('starting', 'running')"
                    " GROUP BY installation_id",
                    (iids,),
                )
            ).fetchall()
        }
        dead_counts = {
            r["installation_id"]: r["n"]
            for r in await (
                await conn.execute(
                    "SELECT installation_id, count(*) AS n FROM jobs"
                    " WHERE installation_id = ANY(%s) AND status = 'dead'"
                    " GROUP BY installation_id",
                    (iids,),
                )
            ).fetchall()
        }
    out = []
    for inst in installs:
        iid = inst["id"]
        overrides = inst["settings"] or {}
        ag = tenant_settings.agent_settings(s, overrides)
        ceiling = tenant_settings.effective_ceiling_usd(s, overrides)
        out.append({
            "id": iid,
            "account_login": inst["account_login"],
            "account_type": inst["account_type"],
            "status": inst["status"],
            "role": inst["role"],
            "last_webhook_at": inst["last_webhook_at"],
            "review_mode": ag.review_mode,
            "spend_usd": inst["spend_usd"],
            "ceiling_usd": ceiling,
            "repositories_count": repo_counts.get(iid, 0),
            "active_sandboxes": sandbox_counts.get(iid, 0),
            "dead_jobs": dead_counts.get(iid, 0),
        })
    return {"installations": out}


# ---------------------------------------------------------------------------
# Overview, spend & health
# ---------------------------------------------------------------------------

_WINDOW_INTERVALS: dict[str, str | None] = {
    "24h": "24 hours",
    "7d": "7 days",
    "30d": "30 days",
    "all": None,
}


@router.get("/installations/{iid}/overview")
async def installation_overview(
    request: Request,
    iid: int,
    actor: ScopedViewer,
    window: Literal["24h", "7d", "30d", "all"] = "30d",
) -> dict[str, Any]:
    s: Settings = request.app.state.settings
    month = spend.month_start()
    interval = _WINDOW_INTERVALS[window]
    window_clause = f" AND created_at >= now() - interval '{interval}'" if interval else ""
    async with _pool(request).connection() as conn:
        inst = await (
            await conn.execute(
                """
                SELECT i.id, i.account_login, i.account_type, i.status, i.settings,
                       i.rate_limit_reset_at, i.last_webhook_at,
                       COALESCE(u.input_tokens, 0) AS input_tokens,
                       COALESCE(u.cached_input_tokens, 0) AS cached_input_tokens,
                       COALESCE(u.output_tokens, 0) AS output_tokens,
                       COALESCE(u.embedding_tokens, 0) AS embedding_tokens,
                       COALESCE(u.spend_usd, 0) AS spend_usd
                FROM installations i
                LEFT JOIN installation_usage_monthly u
                       ON u.installation_id = i.id AND u.month = %s
                WHERE i.id = %s
                """,
                (month, iid),
            )
        ).fetchone()
        if inst is None:
            raise HTTPException(404, "installation not found")

        repos = await (
            await conn.execute(
                """
                SELECT r.id, r.full_name, r.default_branch, r.is_active,
                       r.embedding_status, r.embedding_model, r.updated_at,
                       COALESCE(e.cnt, 0) AS indexed_files
                FROM repositories r
                LEFT JOIN (
                    SELECT repo_id, count(*) AS cnt
                    FROM agent_code_embeddings WHERE installation_id = %s
                    GROUP BY repo_id
                ) e ON e.repo_id = r.id
                WHERE r.installation_id = %s
                ORDER BY r.full_name
                """,
                (iid, iid),
            )
        ).fetchall()

        job_rows = await (
            await conn.execute(
                "SELECT status, count(*) AS n FROM jobs WHERE installation_id = %s"
                " GROUP BY status",
                (iid,),
            )
        ).fetchall()
        dead_jobs = await (
            await conn.execute(
                "SELECT id, kind, priority, serial_key, attempts, max_attempts,"
                " last_error, finished_at, created_at"
                " FROM jobs WHERE installation_id = %s AND status = 'dead'"
                " ORDER BY finished_at DESC NULLS LAST, id DESC LIMIT 50",
                (iid,),
            )
        ).fetchall()

        review_stats = await (
            await conn.execute(
                f"""
                SELECT count(*) AS total_reviews,
                       count(DISTINCT pull_request_id) AS reviewed_prs,
                       count(*) FILTER (WHERE is_shadow) AS shadow_reviews,
                       count(*) FILTER (WHERE NOT is_shadow) AS live_reviews,
                       COALESCE(sum(cost_usd), 0) AS total_cost_usd
                FROM reviews WHERE installation_id = %s{window_clause}
                """,
                (iid,),
            )
        ).fetchone()

        task_stats = await (
            await conn.execute(
                f"""
                SELECT count(*) AS total_tasks,
                       count(*) FILTER (
                           WHERE status IN ('queued', 'running', 'awaiting_review', 'iterating')
                       ) AS active_tasks,
                       count(*) FILTER (WHERE status = 'pr_merged') AS merged_tasks,
                       COALESCE(sum(spend_usd), 0) AS total_cost_usd
                FROM tasks WHERE installation_id = %s{window_clause}
                """,
                (iid,),
            )
        ).fetchone()

        run_stats = await (
            await conn.execute(
                f"""
                SELECT count(*) AS total_runs,
                       count(*) FILTER (
                           WHERE status IN ('starting', 'running')
                       ) AS active_sandboxes,
                       count(*) FILTER (WHERE status = 'succeeded') AS succeeded_runs,
                       count(*) FILTER (
                           WHERE status IN ('failed', 'rejected', 'timed_out', 'budget_exceeded')
                       ) AS failed_runs,
                       COALESCE(sum((token_usage->>'input')::bigint), 0) AS input_tokens,
                       COALESCE(
                           sum((token_usage->>'cached_input')::bigint), 0
                       ) AS cached_input_tokens,
                       COALESCE(sum((token_usage->>'output')::bigint), 0) AS output_tokens,
                       COALESCE(sum(thinking_tokens), 0) AS thinking_tokens,
                       COALESCE(sum((token_usage->>'calls')::bigint), 0) AS calls,
                       COALESCE(sum(cost_usd), 0) AS total_cost_usd
                FROM task_runs WHERE installation_id = %s{window_clause}
                """,
                (iid,),
            )
        ).fetchone()

        attention = await (
            await conn.execute(
                """
                SELECT
                    (SELECT count(*) FROM pull_requests
                     WHERE installation_id = %s AND status = 'failed') AS failed_reviews,
                    (SELECT count(*) FROM tasks
                     WHERE installation_id = %s
                       AND status IN ('failed', 'budget_exhausted')) AS failed_tasks,
                    (SELECT count(*) FROM task_runs
                     WHERE installation_id = %s
                       AND status IN ('starting', 'running')) AS active_sandboxes
                """,
                (iid, iid, iid),
            )
        ).fetchone()

        daily_spend_rows = await (
            await conn.execute(
                """
                WITH days AS (
                    SELECT generate_series(
                        (now() AT TIME ZONE 'UTC')::date - 29,
                        (now() AT TIME ZONE 'UTC')::date,
                        interval '1 day'
                    )::date AS d
                ),
                rv AS (
                    SELECT (created_at AT TIME ZONE 'UTC')::date AS d,
                           COALESCE(sum(cost_usd), 0) AS usd
                    FROM reviews
                    WHERE installation_id = %s AND created_at >= now() - interval '30 days'
                    GROUP BY 1
                ),
                tr AS (
                    SELECT (created_at AT TIME ZONE 'UTC')::date AS d,
                           COALESCE(sum(cost_usd), 0) AS usd
                    FROM task_runs
                    WHERE installation_id = %s AND created_at >= now() - interval '30 days'
                    GROUP BY 1
                )
                SELECT to_char(days.d, 'YYYY-MM-DD') AS date,
                       COALESCE(rv.usd, 0) + COALESCE(tr.usd, 0) AS spend_usd
                FROM days
                LEFT JOIN rv ON rv.d = days.d
                LEFT JOIN tr ON tr.d = days.d
                ORDER BY days.d
                """,
                (iid, iid),
            )
        ).fetchall()

        prev_period: dict[str, Any] | None = None
        if interval:
            prev_row = await (
                await conn.execute(
                    f"""
                    SELECT
                        (SELECT count(*) FROM reviews
                         WHERE installation_id = %s
                           AND created_at >= now() - (interval '{interval}' * 2)
                           AND created_at < now() - interval '{interval}') AS reviews_count,
                        (SELECT count(*) FROM tasks
                         WHERE installation_id = %s
                           AND created_at >= now() - (interval '{interval}' * 2)
                           AND created_at < now() - interval '{interval}') AS tasks_count,
                        (SELECT COALESCE(sum(cost_usd), 0) FROM reviews
                         WHERE installation_id = %s
                           AND created_at >= now() - (interval '{interval}' * 2)
                           AND created_at < now() - interval '{interval}')
                        + (SELECT COALESCE(sum(cost_usd), 0) FROM task_runs
                           WHERE installation_id = %s
                             AND created_at >= now() - (interval '{interval}' * 2)
                             AND created_at < now() - interval '{interval}') AS spend_usd
                    """,
                    (iid, iid, iid, iid),
                )
            ).fetchone()
            if prev_row is not None:
                prev_period = {
                    "reviews_count": int(prev_row["reviews_count"]),
                    "tasks_count": int(prev_row["tasks_count"]),
                    "spend_usd": prev_row["spend_usd"],
                }

    overrides = inst["settings"] or {}
    ceiling = tenant_settings.effective_ceiling_usd(s, overrides)
    ts = tenant_settings.task_settings(s, overrides)
    repo_overrides = overrides.get("repos") if isinstance(overrides.get("repos"), dict) else {}

    m_inp = int(inst["input_tokens"])
    m_cached = int(inst["cached_input_tokens"])
    m_out = int(inst["output_tokens"])
    m_emb = int(inst["embedding_tokens"])

    r_inp = int(run_stats["input_tokens"])
    r_cached = int(run_stats["cached_input_tokens"])
    r_out = int(run_stats["output_tokens"])
    r_think = int(run_stats["thinking_tokens"])
    r_calls = int(run_stats["calls"])

    total_reviews = int(review_stats["total_reviews"])
    total_tasks = int(task_stats["total_tasks"])

    queue_counts = {"pending": 0, "running": 0, "done": 0, "dead": 0}
    for jr in job_rows:
        queue_counts[jr["status"]] = jr["n"]

    repo_list = []
    for r in repos:
        full_name = r["full_name"]
        repo_list.append({
            **r,
            "task_enabled": ts.enabled_for(full_name),
            "overrides": repo_overrides.get(full_name) or {},
        })

    return {
        "window": window,
        "installation": {
            "id": inst["id"],
            "account_login": inst["account_login"],
            "account_type": inst["account_type"],
            "status": inst["status"],
            "rate_limit_reset_at": inst["rate_limit_reset_at"],
            "last_webhook_at": inst["last_webhook_at"],
        },
        "attention": {
            "failed_reviews": int(attention["failed_reviews"]),
            "failed_tasks": int(attention["failed_tasks"]),
            "active_sandboxes": int(attention["active_sandboxes"]),
            "dead_jobs": int(queue_counts["dead"]),
        },
        "settings": overrides,
        "effective": _effective_snapshot(s, overrides),
        "spend": {
            "month": month,
            "spend_usd": inst["spend_usd"],
            "ceiling_usd": ceiling,
            "over_ceiling": Decimal(inst["spend_usd"]) >= ceiling,
            "input_tokens": m_inp,
            "cached_input_tokens": m_cached,
            "uncached_input_tokens": max(m_inp - m_cached, 0),
            "output_tokens": m_out,
            "embedding_tokens": m_emb,
            "cache_hit_rate": _ratio(m_cached, m_inp),
        },
        "reviews": {
            "total_reviews": total_reviews,
            "reviewed_prs": int(review_stats["reviewed_prs"]),
            "shadow_reviews": int(review_stats["shadow_reviews"]),
            "live_reviews": int(review_stats["live_reviews"]),
            "total_cost_usd": review_stats["total_cost_usd"],
            "avg_cost_per_review_usd": (
                round(Decimal(review_stats["total_cost_usd"]) / total_reviews, 6)
                if total_reviews else Decimal("0")
            ),
        },
        "tasks": {
            "total_tasks": total_tasks,
            "active_tasks": int(task_stats["active_tasks"]),
            "merged_tasks": int(task_stats["merged_tasks"]),
            "total_cost_usd": task_stats["total_cost_usd"],
            "avg_cost_per_task_usd": (
                round(Decimal(task_stats["total_cost_usd"]) / total_tasks, 6)
                if total_tasks else Decimal("0")
            ),
            "runs": {
                "total": int(run_stats["total_runs"]),
                "active_sandboxes": int(run_stats["active_sandboxes"]),
                "succeeded": int(run_stats["succeeded_runs"]),
                "failed": int(run_stats["failed_runs"]),
                "input_tokens": r_inp,
                "cached_input_tokens": r_cached,
                "uncached_input_tokens": max(r_inp - r_cached, 0),
                "output_tokens": r_out,
                "visible_output_tokens": max(r_out - r_think, 0),
                "thinking_tokens": r_think,
                "calls": r_calls,
                "cache_hit_rate": _ratio(r_cached, r_inp),
            },
        },
        "repositories": repo_list,
        "queue": queue_counts,
        "dead_jobs": dead_jobs,
        "daily_spend": daily_spend_rows,
        "previous_period": prev_period,
    }


# ---------------------------------------------------------------------------
# Settings (GET / PUT / PATCH) and BYOK Secrets
# ---------------------------------------------------------------------------

@router.get("/installations/{iid}/settings")
async def get_settings(request: Request, iid: int, actor: ScopedViewer) -> dict[str, Any]:
    s: Settings = request.app.state.settings
    async with _pool(request).connection() as conn:
        cur = await conn.execute("SELECT settings FROM installations WHERE id = %s", (iid,))
        row = await cur.fetchone()
    if row is None:
        raise HTTPException(404, "installation not found")
    overrides = row["settings"] or {}
    return {
        "installation_id": iid,
        "settings": overrides,
        "effective": _effective_snapshot(s, overrides),
    }


@router.put("/installations/{iid}/settings")
async def put_settings(
    request: Request, iid: int, actor: ScopedAdmin, body: admin_api.TenantSettings
) -> dict[str, Any]:
    s: Settings = request.app.state.settings
    admin_api.validate_tenant_settings(s, body)
    overrides = body.model_dump(mode="json", exclude_none=True)
    async with _pool(request).connection() as conn, conn.transaction():
        cur = await conn.execute(
            "UPDATE installations SET settings = %s, updated_at = now()"
            " WHERE id = %s RETURNING settings",
            (Jsonb(overrides), iid),
        )
        row = await cur.fetchone()
    if row is None:
        raise HTTPException(404, "installation not found")
    return {
        "installation_id": iid,
        "settings": row["settings"],
        "effective": _effective_snapshot(s, row["settings"] or {}),
    }


@router.patch("/installations/{iid}/settings")
async def patch_settings(
    request: Request, iid: int, actor: ScopedAdmin, patch: dict[str, Any]
) -> dict[str, Any]:
    s: Settings = request.app.state.settings
    async with _pool(request).connection() as conn, conn.transaction():
        cur = await conn.execute(
            "SELECT settings FROM installations WHERE id = %s FOR UPDATE", (iid,)
        )
        row = await cur.fetchone()
        if row is None:
            raise HTTPException(404, "installation not found")
        merged = _deep_merge(row["settings"] or {}, patch)
        try:
            validated = admin_api.TenantSettings.model_validate(merged)
        except ValidationError as exc:
            raise HTTPException(422, exc.errors()) from None
        admin_api.validate_tenant_settings(s, validated)
        cleaned = validated.model_dump(mode="json", exclude_none=True)
        await conn.execute(
            "UPDATE installations SET settings = %s, updated_at = now() WHERE id = %s",
            (Jsonb(cleaned), iid),
        )
    return {
        "installation_id": iid,
        "settings": cleaned,
        "effective": _effective_snapshot(s, cleaned),
    }


class SecretPutBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    api_key: str = Field(min_length=1, max_length=500)


@router.get("/installations/{iid}/secrets")
async def list_secrets(request: Request, iid: int, actor: ScopedViewer) -> dict[str, Any]:
    async with _pool(request).connection() as conn:
        keys = await secrets_store.list_provider_keys(conn, iid)
    return {"secrets": keys}


@router.put("/installations/{iid}/secrets/{provider}")
async def put_secret(
    request: Request,
    iid: int,
    provider: Literal["anthropic", "gemini", "openai"],
    actor: ScopedAdmin,
    body: SecretPutBody,
) -> dict[str, Any]:
    s: Settings = request.app.state.settings
    async with _pool(request).connection() as conn, conn.transaction():
        try:
            meta = await secrets_store.set_provider_key(
                conn, s, iid, provider, body.api_key, actor.login
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        except RuntimeError as exc:
            raise HTTPException(503, str(exc)) from None
    return meta


@router.delete("/installations/{iid}/secrets/{provider}")
async def delete_secret(
    request: Request,
    iid: int,
    provider: Literal["anthropic", "gemini", "openai"],
    actor: ScopedAdmin,
) -> dict[str, Any]:
    async with _pool(request).connection() as conn, conn.transaction():
        deleted = await secrets_store.delete_provider_key(conn, iid, provider)
    return {"provider": provider, "deleted": deleted}


# ---------------------------------------------------------------------------
# Repository re-index & Jobs
# ---------------------------------------------------------------------------

@router.post("/installations/{iid}/repositories/{repo_id}/reindex")
async def reindex_repository(
    request: Request, iid: int, repo_id: int, actor: ScopedAdmin
) -> dict[str, Any]:
    async with _pool(request).connection() as conn, conn.transaction():
        cur = await conn.execute(
            "SELECT id, full_name, is_active FROM repositories"
            " WHERE id = %s AND installation_id = %s FOR UPDATE",
            (repo_id, iid),
        )
        repo = await cur.fetchone()
        if repo is None:
            raise HTTPException(404, "repository not found")
        if not repo["is_active"]:
            raise HTTPException(409, "repository is inactive")
        await conn.execute(
            "UPDATE repositories SET embedding_status = 'pending', updated_at = now()"
            " WHERE id = %s",
            (repo_id,),
        )
        job_id = await queue.enqueue(
            conn, installation_id=iid, kind="repo_backfill", payload={"repo_id": repo_id}
        )
    return {"job_id": job_id, "repo_id": repo_id, "embedding_status": "pending"}


@router.post("/installations/{iid}/repositories/reindex-pending")
async def reindex_pending_repositories(
    request: Request, iid: int, actor: ScopedAdmin
) -> dict[str, Any]:
    queued = 0
    async with _pool(request).connection() as conn, conn.transaction():
        rows = await (
            await conn.execute(
                "SELECT id FROM repositories"
                " WHERE installation_id = %s AND is_active AND embedding_status <> 'ready'"
                " FOR UPDATE",
                (iid,),
            )
        ).fetchall()
        for r in rows:
            await conn.execute(
                "UPDATE repositories SET embedding_status = 'pending', updated_at = now()"
                " WHERE id = %s",
                (r["id"],),
            )
            await queue.enqueue(
                conn, installation_id=iid, kind="repo_backfill", payload={"repo_id": r["id"]}
            )
            queued += 1
    return {"queued": queued}


@router.get("/installations/{iid}/jobs")
async def list_jobs(
    request: Request,
    iid: int,
    actor: ScopedViewer,
    status: admin_api.JobStatus = "dead",
    kind: str | None = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    clauses, params = ["installation_id = %s", "status = %s"], [iid, status]
    if kind is not None:
        clauses.append("kind = %s")
        params.append(kind)
    where_sql = " AND ".join(clauses)
    async with _pool(request).connection() as conn:
        total = (
            await (await conn.execute(f"SELECT count(*) AS n FROM jobs WHERE {where_sql}", params))
            .fetchone()
        )["n"]
        cur = await conn.execute(
            f"""SELECT id, installation_id, kind, priority, serial_key, status, attempts,
                       max_attempts, run_at, locked_at, locked_by, last_error, finished_at,
                       created_at
                FROM jobs WHERE {where_sql}
                ORDER BY id DESC LIMIT %s OFFSET %s""",
            [*params, limit, offset],
        )
        jobs = await cur.fetchall()
    return {
        "jobs": jobs,
        "total": int(total),
        "limit": limit,
        "offset": offset,
        "has_more": offset + len(jobs) < int(total),
    }


class BulkRetryDeadBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str | None = None


@router.post("/installations/{iid}/jobs/retry-dead")
async def retry_dead_jobs(
    request: Request,
    iid: int,
    actor: ScopedAdmin,
    body: BulkRetryDeadBody | None = None,
) -> dict[str, Any]:
    clauses, params = ["installation_id = %s", "status = 'dead'"], [iid]
    if body and body.kind:
        clauses.append("kind = %s")
        params.append(body.kind)
    where_sql = " AND ".join(clauses)
    retried = 0
    async with _pool(request).connection() as conn, conn.transaction():
        rows = await (
            await conn.execute(
                f"SELECT id, serial_key FROM jobs WHERE {where_sql} ORDER BY id FOR UPDATE",
                params,
            )
        ).fetchall()
        pending_keys: set[str] = set()
        if any(r["serial_key"] for r in rows):
            cur = await conn.execute(
                "SELECT serial_key FROM jobs WHERE installation_id = %s AND status = 'pending'"
                " AND serial_key IS NOT NULL",
                (iid,),
            )
            pending_keys = {r["serial_key"] for r in await cur.fetchall()}
        for r in rows:
            skey = r["serial_key"]
            if skey is not None:
                if skey in pending_keys:
                    continue
                pending_keys.add(skey)
            await conn.execute(
                "UPDATE jobs SET status = 'pending', attempts = 0, run_at = now(),"
                " lock_token = NULL, locked_at = NULL, locked_by = NULL,"
                " last_error = NULL, finished_at = NULL WHERE id = %s",
                (r["id"],),
            )
            retried += 1
    return {"retried": retried}


@router.post("/installations/{iid}/jobs/{job_id}/retry")
async def retry_job(
    request: Request, iid: int, job_id: int, actor: ScopedAdmin
) -> dict[str, Any]:
    async with _pool(request).connection() as conn, conn.transaction():
        await admin_api.retry_job_in_db(conn, job_id, installation_id=iid)
    return {"id": job_id, "status": "pending"}


# ---------------------------------------------------------------------------
# Tasks, Live Runs & SSE stream
# ---------------------------------------------------------------------------

@router.get("/installations/{iid}/tasks")
async def list_tasks(
    request: Request,
    iid: int,
    actor: ScopedViewer,
    status: admin_api.TaskStatus | None = None,
    repo: str | None = None,
    q: str | None = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    clauses, params = ["t.installation_id = %s"], [iid]
    if status is not None:
        clauses.append("t.status = %s")
        params.append(status)
    if repo is not None:
        clauses.append("r.full_name = %s")
        params.append(repo)
    if q and q.strip():
        like = f"%{q.strip()}%"
        clauses.append(
            "(t.title ILIKE %s OR r.full_name ILIKE %s OR t.source_key ILIKE %s"
            " OR COALESCE(t.branch, '') ILIKE %s)"
        )
        params.extend([like, like, like, like])
    where_sql = " AND ".join(clauses)
    async with _pool(request).connection() as conn:
        total = (
            await (
                await conn.execute(
                    f"SELECT count(*) AS n FROM tasks t"
                    f" JOIN repositories r ON r.id = t.repo_id WHERE {where_sql}",
                    params,
                )
            ).fetchone()
        )["n"]
        cur = await conn.execute(
            f"""SELECT t.id, r.full_name AS repo, t.source, t.source_key, t.source_url,
                       t.requested_by, t.title, t.status, t.branch, t.pr_number, t.iterations,
                       t.spend_usd, t.last_error, t.created_at, t.updated_at,
                       lr.id AS latest_run_id, lr.status AS latest_run_status,
                       lr.current_phase AS latest_phase, lr.runner AS latest_runner,
                       lr.model AS latest_model, lr.last_heartbeat_at AS latest_heartbeat_at,
                       lr.cost_usd AS latest_cost_usd
                FROM tasks t
                JOIN repositories r ON r.id = t.repo_id
                LEFT JOIN LATERAL (
                    SELECT id, status, current_phase, runner, model, last_heartbeat_at, cost_usd
                    FROM task_runs tr WHERE tr.task_id = t.id ORDER BY tr.id DESC LIMIT 1
                ) lr ON true
                WHERE {where_sql}
                ORDER BY t.id DESC LIMIT %s OFFSET %s""",
            [*params, limit, offset],
        )
        tasks = await cur.fetchall()
        cur = await conn.execute(
            """SELECT count(*) FILTER (WHERE status IN ('starting', 'running')) AS sandboxes,
                      count(*) FILTER (WHERE status = 'succeeded') AS succeeded,
                      count(*) FILTER (WHERE status IN ('failed', 'rejected', 'timed_out',
                                                        'budget_exceeded')) AS failed,
                      COALESCE(sum(cost_usd), 0) AS cost_usd
               FROM task_runs WHERE installation_id = %s""",
            (iid,),
        )
        totals = await cur.fetchone()
    return {
        "tasks": tasks,
        "total": int(total),
        "limit": limit,
        "offset": offset,
        "has_more": offset + len(tasks) < int(total),
        "runs": totals,
    }


async def _load_task_detail(conn, iid: int, task_id: int) -> dict[str, Any] | None:
    cur = await conn.execute(
        """SELECT t.id, t.installation_id, t.repo_id, r.full_name AS repo, t.source,
                  t.source_key, t.source_url, t.source_number, t.requested_by, t.title,
                  t.status, t.branch, t.pull_request_id, t.pr_number, t.iterations,
                  t.extra_iterations, t.spend_usd, t.last_error, t.created_at, t.updated_at
           FROM tasks t JOIN repositories r ON r.id = t.repo_id
           WHERE t.id = %s AND t.installation_id = %s""",
        (task_id, iid),
    )
    task = await cur.fetchone()
    if task is None:
        return None
    runs = await (
        await conn.execute(
            """SELECT id, iteration, attempt, trigger, runner, runner_version, model,
                      sandbox_provider, sandbox_ref, base_sha, start_sha, status,
                      current_phase, failure_reason, deadline_at, last_heartbeat_at,
                      result, verification, token_usage, thinking_tokens, cost_usd,
                      budget_usd, log_excerpt, last_log_tail, started_at, finished_at,
                      created_at, octet_length(patch) AS patch_bytes
               FROM task_runs WHERE task_id = %s ORDER BY id""",
            (task_id,),
        )
    ).fetchall()
    enriched_runs = [
        {
            **r,
            "token_breakdown": _run_token_breakdown(
                r.get("token_usage"), r.get("thinking_tokens", 0)
            ),
        }
        for r in runs
    ]
    events = await (
        await conn.execute(
            """SELECT id, run_id, kind, phase, message, meta, created_at
               FROM task_run_events WHERE task_id = %s
               ORDER BY id DESC LIMIT 200""",
            (task_id,),
        )
    ).fetchall()
    events.reverse()
    return {"task": task, "runs": enriched_runs, "events": events}


@router.get("/installations/{iid}/tasks/{task_id}")
async def get_task(
    request: Request, iid: int, task_id: int, actor: ScopedViewer
) -> dict[str, Any]:
    async with _pool(request).connection() as conn:
        detail = await _load_task_detail(conn, iid, task_id)
    if detail is None:
        raise HTTPException(404, "task not found")
    return detail


def _sse_frame(event: str, data: Any, *, event_id: int | None = None) -> bytes:
    lines = []
    if event_id is not None:
        lines.append(f"id: {event_id}")
    lines.append(f"event: {event}")
    payload = json.dumps(jsonable_encoder(data), separators=(",", ":"))
    lines.append(f"data: {payload}")
    return ("\n".join(lines) + "\n\n").encode("utf-8")


@router.get("/installations/{iid}/tasks/{task_id}/stream")
async def stream_task(
    request: Request,
    iid: int,
    task_id: int,
    actor: ScopedViewer,
    last_event_id: int = 0,
    once: bool = False,
) -> StreamingResponse:
    hdr_last = request.headers.get("Last-Event-ID")
    if hdr_last and hdr_last.isdigit():
        last_event_id = max(last_event_id, int(hdr_last))
    async with _pool(request).connection() as conn:
        detail = await _load_task_detail(conn, iid, task_id)
    if detail is None:
        raise HTTPException(404, "task not found")

    broadcaster = getattr(request.app.state, "task_broadcaster", None)

    async def generate() -> AsyncIterator[bytes]:
        cursor = last_event_id
        last_digest = ""
        while True:
            if await request.is_disconnected():
                return
            async with _pool(request).connection() as conn:
                snap = await _load_task_detail(conn, iid, task_id)
                if snap is None:
                    return
                ev_cur = await conn.execute(
                    """SELECT id, run_id, kind, phase, message, meta, created_at
                       FROM task_run_events WHERE task_id = %s AND id > %s
                       ORDER BY id ASC LIMIT 200""",
                    (task_id, cursor),
                )
                new_events = await ev_cur.fetchall()
            snap_payload = {"task": snap["task"], "runs": snap["runs"]}
            digest = json.dumps(jsonable_encoder(snap_payload), sort_keys=True)
            if digest != last_digest:
                last_digest = digest
                yield _sse_frame("snapshot", snap_payload)
            for ev in new_events:
                cursor = max(cursor, int(ev["id"]))
                yield _sse_frame("run_event", ev, event_id=int(ev["id"]))
            if once:
                return
            if broadcaster is not None and broadcaster.listening:
                await broadcaster.wait(task_id, wait_s=15.0)
                yield b": keepalive\n\n"
            else:
                await asyncio.sleep(1.5)

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/installations/{iid}/tasks/{task_id}/cancel")
async def cancel_task(
    request: Request, iid: int, task_id: int, actor: ScopedAdmin
) -> dict[str, Any]:
    async with _pool(request).connection() as conn, conn.transaction():
        cur = await conn.execute(
            "SELECT * FROM tasks WHERE id = %s AND installation_id = %s FOR UPDATE",
            (task_id, iid),
        )
        task = await cur.fetchone()
        if task is None:
            raise HTTPException(404, "task not found")
        run_row = await (
            await conn.execute(
                "SELECT id FROM task_runs WHERE task_id = %s"
                " AND status IN ('starting', 'running', 'reporting') ORDER BY id DESC LIMIT 1",
                (task_id,),
            )
        ).fetchone()
        outcome = await task_intake.cancel(conn, task, reason=f"portal:{actor.login}")
        if run_row is not None and outcome == "task:cancelled":
            await conn.execute(
                "UPDATE task_runs SET current_phase = 'cancelled' WHERE id = %s",
                (run_row["id"],),
            )
            await conn.execute(
                "INSERT INTO task_run_events (installation_id, task_id, run_id, kind, phase,"
                " message) VALUES (%s, %s, %s, 'status', 'cancelled', %s)",
                (iid, task_id, run_row["id"], f"Cancelled from portal by {actor.login}"),
            )
    return {"task_id": task_id, "outcome": outcome}


@router.post("/installations/{iid}/tasks/{task_id}/retry")
async def retry_task(
    request: Request, iid: int, task_id: int, actor: ScopedAdmin
) -> dict[str, Any]:
    async with _pool(request).connection() as conn, conn.transaction():
        cur = await conn.execute(
            "SELECT * FROM tasks WHERE id = %s AND installation_id = %s FOR UPDATE",
            (task_id, iid),
        )
        task = await cur.fetchone()
        if task is None:
            raise HTTPException(404, "task not found")
        if task["status"] not in task_intake.RESTARTABLE:
            raise HTTPException(409, f"task is {task['status']}, cannot retry")
        extra = (
            "extra_iterations = extra_iterations + 1, "
            if task["status"] == "budget_exhausted"
            else ""
        )
        await conn.execute(
            f"UPDATE tasks SET {extra}status = 'queued', requested_by = %s,"
            " last_error = NULL, updated_at = now() WHERE id = %s",
            (actor.login, task_id),
        )
        trigger = "intake" if task["iterations"] == 0 else "retry"
        await queue.enqueue(
            conn,
            installation_id=iid,
            kind="task_start",
            payload={"task_id": task_id, "trigger": trigger, "actor": actor.login,
                     "human": True, "feedback": []},
        )
    return {"task_id": task_id, "status": "queued"}


# ---------------------------------------------------------------------------
# Wiki Governance
# ---------------------------------------------------------------------------

class PortalSeedRule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    repo_id: int | None = None
    topic_category: str = Field(min_length=1, max_length=100)
    rule_description: str = Field(min_length=1, max_length=280)


class PortalRulePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["deprecate", "promote"]


@router.get("/installations/{iid}/wiki/rules")
async def list_wiki_rules(
    request: Request,
    iid: int,
    actor: ScopedViewer,
    repo_id: int | None = None,
    status: admin_api.RuleStatus | None = "active",
    flagged: bool = False,
    q: str | None = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> dict[str, Any]:
    min_conf = request.app.state.settings.wiki_min_confidence
    async with _pool(request).connection() as conn:
        rules, total = await admin_api.list_rules_data(
            conn,
            min_conf=min_conf,
            installation_id=iid,
            repo_id=repo_id,
            status=status,
            flagged=flagged,
            q=q,
            offset=offset,
            limit=limit,
        )
    return {
        "rules": rules,
        "total": total,
        "limit": limit,
        "offset": offset,
        "has_more": offset + len(rules) < total,
    }


@router.post("/installations/{iid}/wiki/rules")
async def seed_wiki_rule(
    request: Request, iid: int, actor: ScopedAdmin, body: PortalSeedRule
) -> dict[str, Any]:
    async with _pool(request).connection() as conn, conn.transaction():
        if body.repo_id is not None:
            r = await (
                await conn.execute(
                    "SELECT 1 FROM repositories WHERE id = %s AND installation_id = %s",
                    (body.repo_id, iid),
                )
            ).fetchone()
            if r is None:
                raise HTTPException(404, "repository not found")
        rule_id = await admin_api.seed_rule_in_db(
            conn, installation_id=iid, repo_id=body.repo_id,
            topic_category=body.topic_category, rule_description=body.rule_description
        )
    return {"rule_id": rule_id}


@router.patch("/installations/{iid}/wiki/rules/{rule_id}")
async def patch_wiki_rule(
    request: Request, iid: int, rule_id: int, actor: ScopedAdmin, body: PortalRulePatch
) -> dict[str, Any]:
    async with _pool(request).connection() as conn, conn.transaction():
        await admin_api.patch_rule_in_db(
            conn, installation_id=iid, rule_id=rule_id, action=body.action
        )
    return {"rule_id": rule_id, "action": body.action}


@router.get("/installations/{iid}/wiki/candidates")
async def wiki_candidates(
    request: Request, iid: int, actor: ScopedViewer
) -> dict[str, Any]:
    async with _pool(request).connection() as conn:
        return await admin_api.wiki_candidates_data(conn, iid)


@router.post("/installations/{iid}/wiki/candidates/{candidate_id}/dismiss")
async def dismiss_wiki_candidate(
    request: Request, iid: int, candidate_id: int, actor: ScopedAdmin
) -> dict[str, Any]:
    async with _pool(request).connection() as conn, conn.transaction():
        cur = await conn.execute(
            "UPDATE agent_wiki_candidates SET status = 'closed', closed_at = now()"
            " WHERE id = %s AND installation_id = %s AND status = 'open'",
            (candidate_id, iid),
        )
        if cur.rowcount == 0:
            raise HTTPException(404, "open candidate not found")
    return {"candidate_id": candidate_id, "status": "closed"}


# ---------------------------------------------------------------------------
# PR Reviews & Shadow Reviews
# ---------------------------------------------------------------------------

PRStatus = Literal["pending", "processing", "completed", "skipped", "failed", "closed"]


class PortalRerunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    repo_id: int
    pr_number: int


@router.get("/installations/{iid}/reviews")
async def list_pr_reviews(
    request: Request,
    iid: int,
    actor: ScopedViewer,
    status: PRStatus | None = None,
    repo: str | None = None,
    q: str | None = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    clauses, params = ["p.installation_id = %s"], [iid]
    if status is not None:
        clauses.append("p.status = %s")
        params.append(status)
    if repo is not None:
        clauses.append("r.full_name = %s")
        params.append(repo)
    if q and q.strip():
        raw_q = q.strip()
        num = raw_q.lstrip("#")
        if num.isdigit():
            clauses.append("(p.pr_number = %s OR p.title ILIKE %s OR r.full_name ILIKE %s)")
            like = f"%{raw_q}%"
            params.extend([int(num), like, like])
        else:
            like = f"%{raw_q}%"
            clauses.append("(p.title ILIKE %s OR r.full_name ILIKE %s)")
            params.extend([like, like])
    where_sql = " AND ".join(clauses)
    async with _pool(request).connection() as conn:
        total = (
            await (
                await conn.execute(
                    f"SELECT count(*) AS n FROM pull_requests p"
                    f" JOIN repositories r ON r.id = p.repo_id WHERE {where_sql}",
                    params,
                )
            ).fetchone()
        )["n"]
        cur = await conn.execute(
            f"""
            SELECT p.id AS pull_request_id, p.repo_id, r.full_name AS repo,
                   p.pr_number, p.title, p.base_ref, p.status, p.head_sha,
                   p.last_reviewed_sha, p.is_fork, p.is_draft, p.is_agent_authored,
                   p.error, p.updated_at, p.created_at,
                   rv.id AS review_id, rv.is_shadow, rv.model, rv.prompt_version,
                   rv.cost_usd, rv.findings, rv.created_at AS reviewed_at,
                   jb.id AS job_id, jb.status AS job_status, jb.attempts AS job_attempts,
                   jb.max_attempts AS job_max_attempts, jb.last_error AS job_last_error
            FROM pull_requests p
            JOIN repositories r ON r.id = p.repo_id
            LEFT JOIN LATERAL (
                SELECT id, is_shadow, model, prompt_version, cost_usd, findings, created_at
                FROM reviews WHERE pull_request_id = p.id
                ORDER BY superseded ASC, id DESC LIMIT 1
            ) rv ON true
            LEFT JOIN LATERAL (
                SELECT id, status, attempts, max_attempts, last_error
                FROM jobs
                WHERE installation_id = p.installation_id
                  AND kind = 'review'
                  AND serial_key = 'review:' || p.repo_id::text || ':' || p.pr_number::text
                ORDER BY id DESC LIMIT 1
            ) jb ON true
            WHERE {where_sql}
            ORDER BY p.updated_at DESC, p.id DESC LIMIT %s OFFSET %s
            """,
            [*params, limit, offset],
        )
        rows = await cur.fetchall()
    return {
        "reviews": rows,
        "total": int(total),
        "limit": limit,
        "offset": offset,
        "has_more": offset + len(rows) < int(total),
    }


@router.post("/installations/{iid}/reviews/rerun")
async def rerun_pr_review(
    request: Request, iid: int, actor: ScopedAdmin, body: PortalRerunRequest
) -> dict[str, Any]:
    async with _pool(request).connection() as conn, conn.transaction():
        return await admin_api.rerun_review_in_db(
            conn, installation_id=iid, repo_id=body.repo_id, pr_number=body.pr_number
        )


@router.get("/installations/{iid}/reviews/shadow")
async def list_shadow_reviews(
    request: Request,
    iid: int,
    actor: ScopedViewer,
    unlabeled: bool = False,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    async with _pool(request).connection() as conn:
        reviews = await admin_api.list_shadow_reviews_data(
            conn, installation_id=iid, unlabeled=unlabeled, limit=limit
        )
    return {"reviews": reviews}


@router.put("/installations/{iid}/reviews/{review_id}/findings/{finding_id}/label")
async def label_shadow_finding(
    request: Request,
    iid: int,
    review_id: int,
    finding_id: str,
    actor: ScopedLabeller,
    body: admin_api.LabelRequest,
) -> dict[str, Any]:
    async with _pool(request).connection() as conn, conn.transaction():
        await admin_api.label_finding_in_db(
            conn,
            review_id=review_id,
            finding_id=finding_id,
            verdict=body.verdict,
            note=body.note,
            labeled_by=body.labeled_by or actor.login,
            installation_id=iid,
        )
    return {"review_id": review_id, "finding_id": finding_id, "verdict": body.verdict}


@router.get("/installations/{iid}/reviews/shadow/report")
async def shadow_report(
    request: Request, iid: int, actor: ScopedViewer
) -> dict[str, Any]:
    s: Settings = request.app.state.settings
    async with _pool(request).connection() as conn:
        return await admin_api.compute_shadow_report(conn, s, iid)


@router.post("/installations/{iid}/reviews/promote-live")
async def promote_reviews_live(
    request: Request, iid: int, actor: ScopedAdmin
) -> dict[str, Any]:
    return await patch_settings(request, iid, actor, {"review": {"mode": "live"}})


# ---------------------------------------------------------------------------
# Audit Log & Members RBAC
# ---------------------------------------------------------------------------

@router.get("/installations/{iid}/audit")
async def list_audit_events(
    request: Request,
    iid: int,
    actor: ScopedViewer,
    action: str | None = None,
    actor_filter: str | None = Query(default=None, alias="actor"),
    q: str | None = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    clauses, params = ["installation_id = %s"], [iid]
    if action and action.strip():
        clauses.append("method = %s")
        params.append(action.strip().upper())
    if actor_filter and actor_filter.strip():
        clauses.append("lower(actor) = lower(%s)")
        params.append(actor_filter.strip())
    if q and q.strip():
        like = f"%{q.strip()}%"
        clauses.append("(action ILIKE %s OR actor ILIKE %s OR path ILIKE %s)")
        params.extend([like, like, like])
    where_sql = " AND ".join(clauses)
    async with _pool(request).connection() as conn:
        total = (
            await (
                await conn.execute(
                    f"SELECT count(*) AS n FROM audit_events WHERE {where_sql}", params
                )
            ).fetchone()
        )["n"]
        rows = await (
            await conn.execute(
                f"""
                SELECT id, installation_id, actor, action, method, path,
                       request_id, meta, created_at
                FROM audit_events
                WHERE {where_sql}
                ORDER BY id DESC
                LIMIT %s OFFSET %s
                """,
                [*params, limit, offset],
            )
        ).fetchall()
    return {
        "events": rows,
        "total": int(total),
        "limit": limit,
        "offset": offset,
        "has_more": offset + len(rows) < int(total),
    }


class MemberRoleBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Role


@router.get("/installations/{iid}/members")
async def list_members(
    request: Request, iid: int, actor: ScopedViewer
) -> dict[str, Any]:
    async with _pool(request).connection() as conn:
        rows = await (
            await conn.execute(
                """
                SELECT installation_id, github_login, role, added_by, created_at, updated_at
                FROM installation_members
                WHERE installation_id = %s
                ORDER BY lower(github_login)
                """,
                (iid,),
            )
        ).fetchall()
    return {"members": rows}


@router.put("/installations/{iid}/members/{github_login}")
async def upsert_member(
    request: Request,
    iid: int,
    github_login: str,
    actor: ScopedAdmin,
    body: MemberRoleBody,
) -> dict[str, Any]:
    login = github_login.strip().lstrip("@")
    if not login or len(login) > 100 or any(c.isspace() for c in login):
        raise HTTPException(422, "invalid github_login")
    async with _pool(request).connection() as conn, conn.transaction():
        row = await (
            await conn.execute(
                """
                INSERT INTO installation_members (installation_id, github_login, role, added_by)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (installation_id, github_login)
                DO UPDATE SET role = EXCLUDED.role,
                              added_by = EXCLUDED.added_by,
                              updated_at = now()
                RETURNING installation_id, github_login, role, added_by, created_at, updated_at
                """,
                (iid, login, body.role, actor.login),
            )
        ).fetchone()
    return row


@router.delete("/installations/{iid}/members/{github_login}")
async def delete_member(
    request: Request, iid: int, github_login: str, actor: ScopedAdmin
) -> dict[str, Any]:
    login = github_login.strip().lstrip("@")
    async with _pool(request).connection() as conn, conn.transaction():
        cur = await conn.execute(
            "DELETE FROM installation_members"
            " WHERE installation_id = %s AND lower(github_login) = lower(%s)",
            (iid, login),
        )
    return {"github_login": login, "deleted": cur.rowcount > 0}
