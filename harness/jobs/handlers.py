"""Job handlers: the review job flow (spec.md §6) and the memory jobs.

Handlers receive a :class:`JobContext` with the pool, settings, the claimed job
and the :class:`~harness.services.Services` (GitHub, models, workspaces).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from psycopg_pool import AsyncConnectionPool

from harness import spend, tenant_settings
from harness.agents.code import agent as code_agent
from harness.agents.code.agent import RepoRef
from harness.agents.code.diff import _HUNK, is_pruned
from harness.agents.contracts import WikiGuardrailsPayload
from harness.agents.review import agent as review_agent
from harness.agents.review.sinks import CaptureSink, GitHubSink
from harness.agents.wiki import agent as wiki_agent
from harness.config import Settings
from harness.github.client import MAX_PR_FILES, GitHubError, is_bot
from harness.jobs import queue
from harness.jobs.errors import Defer
from harness.jobs.queue import Job
from harness.llm import Metered

log = logging.getLogger(__name__)

__all__ = ["HANDLERS", "Defer", "Handler", "JobContext"]

CHECK_RUN_NAME = "harness/review"
WRITE_PERMISSIONS = {"admin", "maintain", "write"}


@dataclass
class JobContext:
    pool: AsyncConnectionPool
    settings: Settings
    job: Job
    services: Any = None  # harness.services.Services
    finished: bool = field(default=False)

    async def complete_in(self, conn) -> None:
        """Mark the job done inside the caller's transaction (fenced)."""
        await queue.complete(conn, self.job)
        self.finished = True

    def metered(self, installation_id: int) -> Metered:
        return Metered(self.settings, self.services.chat, self.services.embedder, self.pool,
                       installation_id)


Handler = Callable[[JobContext], Awaitable[None]]


async def _load_repo(conn, installation_id: int, repo_id: int) -> dict | None:
    cur = await conn.execute(
        """
        SELECT r.id, r.full_name, r.default_branch, r.is_active, r.embedding_status,
               r.embedding_model, i.settings, i.github_api_url
        FROM repositories r JOIN installations i ON i.id = r.installation_id
        WHERE r.id = %s AND r.installation_id = %s
        """, (repo_id, installation_id))
    return await cur.fetchone()


def _repo_ref(installation_id: int, row: dict) -> RepoRef:
    return RepoRef(installation_id=installation_id, repo_id=row["id"],
                   full_name=row["full_name"], default_branch=row["default_branch"],
                   embedding_status=row["embedding_status"],
                   embedding_model=row["embedding_model"])


# ---------------------------------------------------------------------------
# Review (spec.md §6)
# ---------------------------------------------------------------------------

async def _start_check_run(ctx: JobContext, gh, repo: str, pr_id: int, head: str) -> int | None:
    if not ctx.settings.publish_check_run:
        return None
    async with ctx.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT check_run_id, check_run_sha FROM pull_requests WHERE id = %s", (pr_id,))
        row = await cur.fetchone()
    if row and row["check_run_sha"] == head and row["check_run_id"]:
        return row["check_run_id"]
    try:
        run_id = await gh.create_check_run(repo, name=CHECK_RUN_NAME, head_sha=head)
    except GitHubError as exc:  # e.g. the App lacks checks:write
        log.warning("check run not created", extra={"status": exc.status})
        return None
    async with ctx.pool.connection() as conn, conn.transaction():
        await conn.execute("UPDATE pull_requests SET check_run_id = %s, check_run_sha = %s"
                           " WHERE id = %s AND head_sha = %s", (run_id, head, pr_id, head))
    return run_id


async def _finish_check_run(gh, repo: str, run_id: int | None, *, blocks: bool,
                            count: int, block_severity: str) -> None:
    if run_id is None:
        return
    title = (f"{count} finding(s); at least one is {block_severity} or above" if blocks
             else f"{count} finding(s) below {block_severity}" if count else "No findings")
    try:
        await gh.complete_check_run(repo, run_id, conclusion="failure" if blocks else "success",
                                    title=title,
                                    summary="Advisory review by pg-swe-harness. See the PR "
                                            "review for details.")
    except GitHubError as exc:
        log.warning("check run not completed", extra={"status": exc.status})


async def handle_review(ctx: JobContext) -> None:
    job, payload = ctx.job, ctx.job.payload
    iid, head_sha, pr_id = job.installation_id, payload["head_sha"], payload["pull_request_id"]
    stages: dict[str, int] = {}
    async with ctx.pool.connection() as conn:
        async with conn.transaction():
            # 1. Staleness check.
            cur = await conn.execute(
                "SELECT status, head_sha, base_sha, last_reviewed_sha, pr_number, title,"
                " is_agent_authored FROM pull_requests WHERE id = %s AND installation_id = %s",
                (pr_id, iid))
            pr = await cur.fetchone()
            if (pr is None or pr["status"] == "closed" or pr["head_sha"] != head_sha
                    or (pr["last_reviewed_sha"] == head_sha and not payload.get("force"))):
                log.info("review stale", extra={"job_id": job.id})
                await ctx.complete_in(conn)
                return
            repo_row = await _load_repo(conn, iid, payload["repo_id"])
            if repo_row is None or not repo_row["is_active"]:
                await ctx.complete_in(conn)
                return
            agent = tenant_settings.agent_settings(
                ctx.settings, repo_row["settings"], repo_full_name=repo_row["full_name"])

            # 2. Spend check (§8.2).
            status = await spend.spend_status(conn, ctx.settings, iid)
            if status.over_ceiling:
                await conn.execute(
                    "UPDATE pull_requests SET status = 'skipped', error = 'spend_ceiling',"
                    " updated_at = now() WHERE id = %s AND head_sha = %s", (pr_id, head_sha))
                notify = await spend.claim_ceiling_notice(conn, iid)
                await ctx.complete_in(conn)
            else:
                notify = None
                # 3. Mark processing.
                await conn.execute(
                    "UPDATE pull_requests SET status = 'processing', updated_at = now()"
                    " WHERE id = %s AND head_sha = %s", (pr_id, head_sha))

    gh = ctx.services.github_for(iid, repo_row["github_api_url"])
    repo_name = repo_row["full_name"]
    if notify is not None:
        if notify and agent.review_mode == "live":  # shadow tenants never see a post
            try:
                await gh.comment_on_issue(
                    repo_name, pr["pr_number"],
                    "pg-swe-harness has reached this installation's monthly spend ceiling, so "
                    "reviews are paused until next month or until an operator raises it.")
            except GitHubError:
                log.warning("ceiling notice not posted", extra={"installation_id": iid})
        return

    live = agent.review_mode == "live"
    check_run = await _start_check_run(ctx, gh, repo_name, pr_id, head_sha) if live else None

    # 4. Shared inputs.
    t0 = time.monotonic()
    pr_meta = await gh.pr(repo_name, pr["pr_number"])
    files = await gh.pr_files(repo_name, pr["pr_number"])
    labels = [lb.get("name", "") for lb in pr_meta.get("labels") or []]
    paths = [f["filename"] for f in files if not is_pruned(f["filename"], agent.prune_patterns)]
    ref = _repo_ref(iid, repo_row)

    # 5. Fan-out.
    code_llm, wiki_llm, review_llm = (ctx.metered(iid) for _ in range(3))

    async def code_stage():
        s = time.monotonic()
        try:
            return await asyncio.wait_for(code_agent.review_context(
                pool=ctx.pool, settings=ctx.settings, agent=agent, llm=code_llm,
                open_workspace=lambda name: ctx.services.open_workspace(gh, name), repo=ref,
                pr_number=pr["pr_number"], head_sha=head_sha, base_sha=pr["base_sha"]),
                ctx.settings.code_agent_timeout_s)
        finally:
            stages["code_agent_ms"] = int((time.monotonic() - s) * 1000)

    async def wiki_stage() -> WikiGuardrailsPayload:
        s = time.monotonic()
        try:
            return await asyncio.wait_for(wiki_agent.guardrails(
                pool=ctx.pool, settings=ctx.settings, agent=agent, llm=wiki_llm,
                installation_id=iid, repo_id=ref.repo_id, title=pr["title"], labels=labels,
                paths=paths), ctx.settings.wiki_agent_timeout_s)
        except Exception:
            log.warning("wiki agent failed; reviewing without rules", exc_info=True,
                        extra={"job_id": job.id})
            return WikiGuardrailsPayload(installation_id=iid, repo_id=ref.repo_id,
                                         retrieval_skipped_reason="error")
        finally:
            stages["wiki_agent_ms"] = int((time.monotonic() - s) * 1000)

    code, wiki = await asyncio.gather(code_stage(), wiki_stage())

    # 6. Review and publish.
    s = time.monotonic()
    result = await review_agent.review(settings=ctx.settings, agent=agent, llm=review_llm,
                                       code=code, wiki=wiki, title=pr["title"])
    stages["review_agent_ms"] = int((time.monotonic() - s) * 1000)
    totals = review_llm.totals
    for other in (code_llm, wiki_llm):
        o = other.totals
        totals.input_tokens += o.input_tokens
        totals.cached_input_tokens += o.cached_input_tokens
        totals.output_tokens += o.output_tokens
        totals.embedding_tokens += o.embedding_tokens
        totals.cost_usd += o.cost_usd

    if live:
        sink = GitHubSink(ctx.pool, gh, job=job, installation_id=iid, pull_request_id=pr_id,
                          repo=repo_name, pr_number=pr["pr_number"],
                          post_when_clean=agent.post_when_clean)
        outcome = await sink.publish(result, prompt_version=agent.prompt_version,
                                     model=agent.review_model, totals=totals)
        ctx.finished = outcome.fenced
        if outcome.fenced:
            await _finish_check_run(gh, repo_name, check_run,
                                    blocks=result.blocks(agent.block_severity),
                                    count=len(result.findings),
                                    block_severity=agent.block_severity)
    else:
        await CaptureSink(ctx.pool, installation_id=iid, pull_request_id=pr_id).publish(
            result, prompt_version=agent.prompt_version, model=agent.review_model,
            totals=totals)
        # Shadow-only tenants: nothing is posted, but the job still finishes the PR state
        # so it is not left 'processing'.
        async with ctx.pool.connection() as conn, conn.transaction():
            await conn.execute(
                "UPDATE pull_requests SET status = 'completed', last_reviewed_sha = %s,"
                " error = NULL, updated_at = now() WHERE id = %s AND head_sha = %s",
                (head_sha, pr_id, head_sha))
            await ctx.complete_in(conn)

    # 7. Post-review hook: findings on agent-authored PRs go back to the Task
    # Orchestrator as an iteration trigger (review-agent §4.3, task-orchestrator §9).
    if pr["is_agent_authored"] and live and ctx.finished:
        from harness.tasks import orchestrator

        outcome = await orchestrator.on_review(
            ctx.pool, ctx.settings, installation_id=iid, pull_request_id=pr_id,
            head_sha=head_sha, findings=[f.record() for f in result.findings])
        log.info("agent PR review handed to the task orchestrator",
                 extra={"pull_request_id": pr_id, "outcome": outcome})

    log.info("review completed", extra={
        "job_id": job.id, "installation_id": iid, "repo_id": ref.repo_id,
        "pr_number": pr["pr_number"], "head_sha": head_sha, "mode": agent.review_mode,
        "prompt_version": agent.prompt_version, "prune_stats": code.prune_stats.model_dump(),
        "code_neighbors": len(code.code_neighbors),
        "code_skip": code.retrieval_skipped_reason,
        "wiki_rules": len(wiki.org_rules) + len(wiki.repo_rules),
        "wiki_skip": wiki.retrieval_skipped_reason, "token_usage": totals.as_json(),
        "cache_hit": round(totals.cached_input_tokens / totals.input_tokens, 3)
        if totals.input_tokens else None,
        "findings_inline": sum(f.posted_inline for f in result.findings),
        "findings_body": sum(not f.posted_inline for f in result.findings),
        "findings_dropped": len(result.dropped), "total_ms": int((time.monotonic() - t0) * 1000),
        **stages})


# ---------------------------------------------------------------------------
# Memory jobs (code-agent §5, wiki-agent §5)
# ---------------------------------------------------------------------------

async def _memory_prelude(ctx: JobContext) -> tuple[dict, Any] | None:
    """Common checks: repo still active, tenant under its ceiling."""
    async with ctx.pool.connection() as conn:
        row = await _load_repo(conn, ctx.job.installation_id, ctx.job.payload["repo_id"])
    if row is None or not row["is_active"]:
        return None
    await code_agent.ensure_budget(ctx.pool, ctx.settings, ctx.job.installation_id)
    gh = ctx.services.github_for(ctx.job.installation_id, row["github_api_url"])
    return row, gh


async def _checkpoint(ctx: JobContext, key: str, value: Any) -> None:
    async with ctx.pool.connection() as conn, conn.transaction():
        await queue.save_payload(conn, ctx.job, {**ctx.job.payload, key: value})


async def handle_code_memory(ctx: JobContext) -> None:
    pre = await _memory_prelude(ctx)
    if pre is None:
        return
    row, gh = pre
    iid = ctx.job.installation_id
    agent = tenant_settings.agent_settings(
        ctx.settings, row["settings"], repo_full_name=row["full_name"])
    ref, llm = _repo_ref(iid, row), ctx.metered(iid)
    done = set(ctx.job.payload.get("done", []))
    ws = await ctx.services.open_workspace(gh, row["full_name"])
    try:
        for merge in ctx.job.payload.get("merges", []):
            if merge["pr_number"] in done or not merge.get("merge_sha"):
                continue
            files = await gh.pr_files(row["full_name"], merge["pr_number"])
            result = await code_agent.apply_merge(
                pool=ctx.pool, settings=ctx.settings, agent=agent, llm=llm, ws=ws, repo=ref,
                merge_sha=merge["merge_sha"], files=files,
                truncated=len(files) >= MAX_PR_FILES)
            if result.needs_backfill:
                async with ctx.pool.connection() as conn, conn.transaction():
                    await queue.enqueue(conn, installation_id=iid, kind="repo_backfill",
                                        payload={"repo_id": ref.repo_id})
                return
            done.add(merge["pr_number"])
            await _checkpoint(ctx, "done", sorted(done))
    finally:
        ws.close()


async def handle_backfill(ctx: JobContext) -> None:
    pre = await _memory_prelude(ctx)
    if pre is None:
        return
    row, gh = pre
    iid = ctx.job.installation_id
    agent = tenant_settings.agent_settings(
        ctx.settings, row["settings"], repo_full_name=row["full_name"])
    ws = await ctx.services.open_workspace(gh, row["full_name"])
    try:
        await code_agent.backfill(
            pool=ctx.pool, settings=ctx.settings, agent=agent, llm=ctx.metered(iid), ws=ws,
            repo=_repo_ref(iid, row), cursor=ctx.job.payload.get("cursor"),
            checkpoint=lambda c: _checkpoint(ctx, "cursor", c))
    finally:
        ws.close()


def _hunk_headers(patch: str | None) -> list[str]:
    out = []
    for line in (patch or "").split("\n"):
        m = _HUNK.match(line)
        if m and m.group(5).strip():
            out.append(m.group(5).strip())
    return out


async def _human_comments(gh, repo: str, number: int, bot_login: str | None) -> list[str]:
    """Review comments and review bodies by humans with write access (wiki §5.1)."""
    comments = await gh.pr_review_comments(repo, number)
    reviews = await gh.pr_reviews(repo, number)
    perms: dict[str, bool] = {}
    out = []
    for item in [*reviews, *comments]:
        user, body = item.get("user"), (item.get("body") or "").strip()
        if not body or is_bot(user, bot_login):
            continue
        login = user["login"]
        if login not in perms:
            perms[login] = await gh.permission(repo, login) in WRITE_PERMISSIONS
        if perms[login]:
            path = item.get("path")
            out.append(f"[{path}] {body}" if path else body)
    return out


async def handle_wiki_memory(ctx: JobContext) -> None:
    pre = await _memory_prelude(ctx)
    if pre is None:
        return
    row, gh = pre
    iid = ctx.job.installation_id
    agent = tenant_settings.agent_settings(
        ctx.settings, row["settings"], repo_full_name=row["full_name"])
    llm = ctx.metered(iid)
    done = set(ctx.job.payload.get("done", []))
    for merge in ctx.job.payload.get("merges", []):
        n = merge["pr_number"]
        if n in done:
            continue
        meta = await gh.pr(row["full_name"], n)
        files = await gh.pr_files(row["full_name"], n)
        async with ctx.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT is_agent_authored, is_fork FROM pull_requests"
                " WHERE repo_id = %s AND pr_number = %s AND installation_id = %s",
                (row["id"], n, iid))
            pr_row = await cur.fetchone() or {"is_agent_authored": False, "is_fork": True}
        untrusted_body = pr_row["is_agent_authored"] or pr_row["is_fork"]
        kept = [f for f in files if not is_pruned(f["filename"], agent.prune_patterns)]
        pr = wiki_agent.MergedPR(
            number=n, title=meta.get("title") or "",
            body="" if untrusted_body else (meta.get("body") or ""),
            paths=[f["filename"] for f in kept],
            hunk_headers=[h for f in kept for h in _hunk_headers(f.get("patch"))],
            human_comments=await _human_comments(gh, row["full_name"], n,
                                                 ctx.services.bot_login))
        await code_agent.ensure_budget(ctx.pool, ctx.settings, iid)
        for candidate in await wiki_agent.extract(llm, ctx.settings, agent.summary_model, pr):
            await code_agent.ensure_budget(ctx.pool, ctx.settings, iid)
            outcome = await wiki_agent.consolidate(
                pool=ctx.pool, settings=ctx.settings, llm=llm, model=agent.summary_model,
                installation_id=iid, repo_id=row["id"], pr_number=n, candidate=candidate)
            log.info("wiki candidate", extra={"pr_number": n, "outcome": outcome})
        done.add(n)
        await _checkpoint(ctx, "done", sorted(done))


async def handle_wiki_reembed(ctx: JobContext) -> None:
    iid = ctx.job.installation_id
    await code_agent.ensure_budget(ctx.pool, ctx.settings, iid)
    await wiki_agent.reembed(pool=ctx.pool, settings=ctx.settings, llm=ctx.metered(iid),
                             installation_id=iid, cursor=ctx.job.payload.get("cursor"),
                             checkpoint=lambda c: _checkpoint(ctx, "cursor", c))


HANDLERS: dict[str, Handler] = {
    "review": handle_review,
    "code_memory_update": handle_code_memory,
    "wiki_memory_update": handle_wiki_memory,
    "repo_backfill": handle_backfill,
    "wiki_reembed": handle_wiki_reembed,
}


def _task_handlers() -> None:
    from harness.tasks import orchestrator

    HANDLERS["task_start"] = orchestrator.handle_task_start
    HANDLERS["task_finalize"] = orchestrator.handle_task_finalize


_task_handlers()
