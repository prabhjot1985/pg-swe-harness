"""Job handlers.

M0 ships the review job's control flow (spec.md §6 steps 1-3 and the publish
fence of step 6) with a no-op reviewer, and no-op memory handlers. The agents
replace the no-op bodies in M1.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime

from psycopg_pool import AsyncConnectionPool

from harness import spend
from harness.config import Settings
from harness.jobs import queue
from harness.jobs.queue import Job

log = logging.getLogger(__name__)


class Defer(Exception):  # noqa: N818
    """Return the job to pending until ``run_at`` without consuming an attempt."""

    def __init__(self, run_at: datetime, reason: str):
        super().__init__(reason)
        self.run_at = run_at
        self.reason = reason


@dataclass
class JobContext:
    pool: AsyncConnectionPool
    settings: Settings
    job: Job
    finished: bool = field(default=False)

    async def complete_in(self, conn) -> None:
        """Mark the job done inside the caller's transaction (fenced)."""
        await queue.complete(conn, self.job)
        self.finished = True


Handler = Callable[[JobContext], Awaitable[None]]


async def handle_review(ctx: JobContext) -> None:
    job, payload = ctx.job, ctx.job.payload
    head_sha = payload["head_sha"]
    async with ctx.pool.connection() as conn:
        async with conn.transaction():
            # 1. Staleness check.
            cur = await conn.execute(
                "SELECT status, head_sha, last_reviewed_sha FROM pull_requests"
                " WHERE id = %s AND installation_id = %s",
                (payload["pull_request_id"], job.installation_id),
            )
            pr = await cur.fetchone()
            stale = (
                pr is None
                or pr["status"] == "closed"
                or pr["head_sha"] != head_sha
                or (pr["last_reviewed_sha"] == head_sha and not payload.get("force"))
            )
            if stale:
                log.info("review stale", extra={"job_id": job.id})
                await ctx.complete_in(conn)
                return

            # 2. Spend check (§8.2).
            status = await spend.spend_status(conn, ctx.settings, job.installation_id)
            if status.over_ceiling:
                await conn.execute(
                    "UPDATE pull_requests SET status = 'skipped', error = 'spend_ceiling',"
                    " updated_at = now() WHERE id = %s AND head_sha = %s",
                    (payload["pull_request_id"], head_sha),
                )
                if await spend.claim_ceiling_notice(conn, job.installation_id):
                    # M1: GitHubSink posts the one notice comment for this month here.
                    log.warning("spend ceiling reached",
                                extra={"installation_id": job.installation_id,
                                       "pull_request_id": payload["pull_request_id"]})
                await ctx.complete_in(conn)
                return

            # 3. Mark processing.
            await conn.execute(
                "UPDATE pull_requests SET status = 'processing', updated_at = now()"
                " WHERE id = %s AND head_sha = %s",
                (payload["pull_request_id"], head_sha),
            )

        # 4-5. Shared inputs and the Code/Wiki fan-out arrive in M1.

        # 6. Publish (no-op reviewer): fenced by lock_token and head_sha.
        async with conn.transaction():
            await conn.execute(
                "UPDATE pull_requests SET status = 'completed', last_reviewed_sha = %s,"
                " error = NULL, updated_at = now() WHERE id = %s AND head_sha = %s",
                (head_sha, payload["pull_request_id"], head_sha),
            )
            await ctx.complete_in(conn)
    log.info("review completed (noop)", extra={"job_id": job.id,
                                                "installation_id": job.installation_id})


async def handle_memory(ctx: JobContext) -> None:
    """Shared shell for memory, backfill and re-embed jobs (no-op body in M0)."""
    async with ctx.pool.connection() as conn:
        status = await spend.spend_status(conn, ctx.settings, ctx.job.installation_id)
    if status.over_ceiling:
        raise Defer(spend.next_month_start(), "spend_ceiling")
    log.info("memory job completed (noop)", extra={"job_id": ctx.job.id, "kind": ctx.job.kind})


HANDLERS: dict[str, Handler] = {
    "review": handle_review,
    "code_memory_update": handle_memory,
    "wiki_memory_update": handle_memory,
    "repo_backfill": handle_memory,
    "wiki_reembed": handle_memory,
    # task_start / task_finalize: Task Orchestrator (M2).
}
