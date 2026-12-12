"""Worker process: claims and runs jobs, and runs maintenance loops (spec.md §5)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import timedelta

from psycopg_pool import AsyncConnectionPool

from harness import feedback
from harness.agents.wiki import agent as wiki_agent
from harness.config import Settings
from harness.github.app import RateLimited
from harness.jobs import queue
from harness.jobs.handlers import HANDLERS, Defer, Handler, JobContext
from harness.jobs.queue import Job, LeaseLost

log = logging.getLogger(__name__)

# Advisory lock ids for maintenance loops (§5.5).
LOCK_REAPER = 0x68_0001
LOCK_RETENTION = 0x68_0002
LOCK_REACTIONS = 0x68_0003
LOCK_WIKI_FEEDBACK = 0x68_0004
LOCK_SANDBOX_REAPER = 0x68_0005


class Worker:
    def __init__(self, pool: AsyncConnectionPool, settings: Settings,
                 handlers: dict[str, Handler] | None = None, services=None):
        self.pool = pool
        self.settings = settings
        self.handlers = handlers if handlers is not None else HANDLERS
        self.services = services
        self.poller = feedback.ReactionsPoller(pool, settings, services) if services else None
        self._stop = asyncio.Event()

    def stop(self) -> None:
        self._stop.set()

    # -- main loop -------------------------------------------------------

    async def run(self) -> None:
        log.info("worker started", extra={"worker_id": self.settings.worker_id})
        tasks = [asyncio.create_task(self._slot(i))
                 for i in range(self.settings.worker_concurrency)]
        tasks += [
            asyncio.create_task(self._periodic(LOCK_REAPER, 60, self.reap)),
            asyncio.create_task(self._periodic(LOCK_RETENTION, 3600, self.prune)),
            asyncio.create_task(self._periodic(LOCK_WIKI_FEEDBACK,
                                               self.settings.wiki_feedback_interval_s,
                                               self.aggregate_wiki_feedback)),
        ]
        if self.services is not None and getattr(self.services, "sandbox", None) is not None:
            tasks.append(asyncio.create_task(self._periodic_unlocked_tx(
                LOCK_SANDBOX_REAPER, 60, self.reap_sandboxes)))
        if self.poller is not None:
            tasks.append(asyncio.create_task(self._periodic_unlocked_tx(
                LOCK_REACTIONS, self.settings.reactions_poll_interval_s, self.poller.run)))
        await self._stop.wait()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        log.info("worker stopped", extra={"worker_id": self.settings.worker_id})

    async def _slot(self, n: int) -> None:
        while not self._stop.is_set():
            try:
                ran = await self.run_once()
            except Exception:
                log.exception("worker slot error", extra={"slot": n})
                ran = False
            if not ran:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._stop.wait(), self.settings.poll_interval_s)

    async def run_once(self) -> bool:
        """Claim and run one job. Returns False when nothing was runnable."""
        async with self.pool.connection() as conn:
            job = await queue.claim(conn, worker_id=self.settings.worker_id,
                                    max_concurrent=self.settings.max_concurrent_per_install)
        if job is None:
            return False
        await self.execute(job)
        return True

    # -- one job -----------------------------------------------------------

    async def execute(self, job: Job) -> None:
        extra = {"job_id": job.id, "kind": job.kind, "installation_id": job.installation_id,
                 "attempt": job.attempts}
        handler = self.handlers.get(job.kind)
        ctx = JobContext(pool=self.pool, settings=self.settings, job=job,
                         services=self.services)
        if handler is None:
            await self._fenced(queue.fail, job, f"no handler for kind {job.kind}")
            log.error("no handler for job kind", extra=extra)
            return

        work = asyncio.create_task(handler(ctx))
        beat = asyncio.create_task(self._heartbeat(job, work))
        try:
            await work
            if not ctx.finished:
                await self._fenced(queue.complete, job)
            log.info("job done", extra=extra)
        except asyncio.CancelledError:
            if beat.done() and isinstance(beat.exception(), LeaseLost):
                log.warning("job lease lost; work discarded", extra=extra)
                return
            raise
        except LeaseLost:
            log.warning("job lease lost; work discarded", extra=extra)
        except Defer as d:
            await self._fenced(queue.requeue, job, run_at=d.run_at, refund_attempt=True,
                               error=d.reason)
            log.info("job deferred", extra={**extra, "reason": d.reason})
        except RateLimited as rl:
            await self._rate_limited(job, rl)
            log.warning("job rate limited", extra={**extra, "reset_at": rl.reset_at.isoformat()})
        except Exception as exc:
            status = await self._fenced(queue.fail, job, f"{type(exc).__name__}: {exc}"[:2000])
            log.exception("job failed", extra={**extra, "status": status})
        finally:
            beat.cancel()
            with contextlib.suppress(asyncio.CancelledError, LeaseLost):
                await beat

    async def _fenced(self, fn, job: Job, *args, **kwargs):
        try:
            async with self.pool.connection() as conn, conn.transaction():
                return await fn(conn, job, *args, **kwargs)
        except LeaseLost:
            log.warning("job lease lost", extra={"job_id": job.id})
            return None

    async def _rate_limited(self, job: Job, rl: RateLimited) -> None:
        try:
            async with self.pool.connection() as conn, conn.transaction():
                # Pauses all of this tenant's jobs on every worker (§5.4).
                await conn.execute(
                    "UPDATE installations SET rate_limit_reset_at ="
                    " GREATEST(COALESCE(rate_limit_reset_at, %s), %s) WHERE id = %s",
                    (rl.reset_at, rl.reset_at, job.installation_id),
                )
                await queue.requeue(conn, job, run_at=rl.reset_at, refund_attempt=True,
                                    error="rate_limited")
        except LeaseLost:
            log.warning("job lease lost", extra={"job_id": job.id})

    async def _heartbeat(self, job: Job, work: asyncio.Task) -> None:
        while True:
            await asyncio.sleep(self.settings.heartbeat_s)
            try:
                async with self.pool.connection() as conn, conn.transaction():
                    await queue.heartbeat(conn, job)
            except LeaseLost:
                work.cancel()
                raise

    # -- maintenance ---------------------------------------------------------

    async def _periodic(self, lock_id: int, interval_s: float, fn) -> None:
        while not self._stop.is_set():
            try:
                async with self.pool.connection() as conn, conn.transaction():
                    cur = await conn.execute("SELECT pg_try_advisory_xact_lock(%s) AS ok",
                                             (lock_id,))
                    if (await cur.fetchone())["ok"]:
                        await fn(conn)
            except Exception:
                log.exception("maintenance loop error", extra={"lock_id": lock_id})
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), interval_s)

    async def _periodic_unlocked_tx(self, lock_id: int, interval_s: float, fn) -> None:
        """Like :meth:`_periodic`, but for loops that call GitHub: a session-level lock,
        and no transaction held open across network calls."""
        while not self._stop.is_set():
            try:
                async with self.pool.connection() as conn:
                    cur = await conn.execute("SELECT pg_try_advisory_lock(%s) AS ok", (lock_id,))
                    if (await cur.fetchone())["ok"]:
                        try:
                            await fn()
                        finally:
                            await conn.execute("SELECT pg_advisory_unlock(%s)", (lock_id,))
            except Exception:
                log.exception("maintenance loop error", extra={"lock_id": lock_id})
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), interval_s)

    async def reap_sandboxes(self) -> None:
        from harness.tasks import orchestrator

        counts = await orchestrator.reap(self.pool, self.settings, self.services.sandbox)
        if any(counts.values()):
            log.warning("sandbox reaper", extra=counts)

    async def aggregate_wiki_feedback(self, conn) -> None:
        n = await wiki_agent.aggregate_feedback(conn)
        if n:
            log.info("wiki feedback applied", extra={"count": n})

    async def reap(self, conn) -> None:
        n = await queue.reap_stale(conn, lease_timeout=timedelta(
            seconds=self.settings.lease_timeout_s))
        if n:
            log.warning("reaped stale jobs", extra={"count": n})

    async def prune(self, conn) -> None:
        counts = await queue.prune(conn, done_days=self.settings.done_retention_days,
                                   dead_days=self.settings.dead_retention_days,
                                   delivery_days=self.settings.delivery_retention_days)
        log.info("retention pruning", extra=counts)
