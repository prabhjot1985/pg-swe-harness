"""Shared Postgres LISTEN/NOTIFY fan-out for live task SSE streams."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import defaultdict

import psycopg

log = logging.getLogger(__name__)


class TaskBroadcaster:
    """Multiplexes Postgres ``task_updates`` notifications across SSE viewers.

    A single dedicated autocommit connection runs ``LISTEN task_updates`` for the API
    process so many open live-run tabs do not poll Postgres or hold pool connections.
    """

    def __init__(self, dsn: str):
        self._dsn = dsn
        self._waiters: dict[int, set[asyncio.Event]] = defaultdict(set)
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self.listening = False

    async def start(self) -> None:
        if self._task is None:
            self._stop.clear()
            self._task = asyncio.create_task(self._run(), name="task-sse-broadcaster")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        self.listening = False

    def publish(self, task_id: int) -> None:
        for ev in list(self._waiters.get(task_id, ())):
            ev.set()

    async def wait(self, task_id: int, *, wait_s: float) -> None:
        ev = asyncio.Event()
        self._waiters[task_id].add(ev)
        try:
            async with asyncio.timeout(wait_s):
                await ev.wait()
        except TimeoutError:
            pass
        finally:
            bucket = self._waiters.get(task_id)
            if bucket is not None:
                bucket.discard(ev)
                if not bucket:
                    self._waiters.pop(task_id, None)

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                conn = await psycopg.AsyncConnection.connect(self._dsn, autocommit=True)
                async with conn:
                    await conn.execute("LISTEN task_updates")
                    self.listening = True
                    while not self._stop.is_set():
                        gen = conn.notifies(timeout=10.0)
                        async for notify in gen:
                            if self._stop.is_set():
                                break
                            try:
                                tid = int(notify.payload)
                            except ValueError:
                                continue
                            self.publish(tid)
            except asyncio.CancelledError:
                raise
            except Exception:
                self.listening = False
                log.warning("SSE listener reconnecting", exc_info=True)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._stop.wait(), timeout=2.0)
