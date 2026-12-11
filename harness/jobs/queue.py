"""Durable fair-share job queue on Postgres (spec.md §5).

Every function here takes an open connection and must run inside the caller's
transaction. State changes on a claimed job are fenced by ``lock_token``
(spec.md §5.4): when the fence fails, :class:`LeaseLost` is raised and the
caller must discard its work.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from psycopg import AsyncConnection, errors
from psycopg.types.json import Jsonb

log = logging.getLogger(__name__)

PRIORITY: dict[str, int] = {
    "task_finalize": 12,
    "review": 10,
    "code_memory_update": 5,
    "wiki_memory_update": 5,
    "task_start": 3,
    "repo_backfill": 1,
    "wiki_reembed": 1,
}

MEMORY_KINDS = {"code_memory_update", "wiki_memory_update"}


class LeaseLost(Exception):  # noqa: N818
    """The job's lease was taken over; the holder must stop and discard its work."""


@dataclass
class Job:
    id: int
    installation_id: int
    kind: str
    payload: dict[str, Any]
    attempts: int
    max_attempts: int
    lock_token: uuid.UUID
    serial_key: str | None


def serial_key_for(kind: str, installation_id: int, payload: dict[str, Any]) -> str | None:
    """Serial keys from spec.md §5.1."""
    match kind:
        case "review":
            return f"review:{payload['repo_id']}:{payload['pr_number']}"
        case "code_memory_update" | "repo_backfill":
            return f"code:{payload['repo_id']}"
        case "wiki_memory_update":
            return f"wiki:{payload['repo_id']}"
        case "task_start":
            if payload.get("task_id") is not None:
                return f"task:{payload['task_id']}"
            return f"task:item:{payload['project_item_id']}"
        case "wiki_reembed":
            return f"wiki_reembed:{installation_id}"
        case _:
            return None


def backoff(attempts: int) -> timedelta:
    """Retry delay after the ``attempts``-th failure: 60 s, 5 min, then 30 min (§5.4)."""
    return timedelta(seconds={1: 60, 2: 300}.get(attempts, 1800))


def _merged(first: list, second: list) -> list:
    """Concatenate merge lists, dropping repeats while keeping order."""
    out, seen = [], set()
    for item in [*first, *second]:
        key = repr(sorted(item.items())) if isinstance(item, dict) else repr(item)
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


# ---------------------------------------------------------------------------
# Enqueue with coalescing (§5.2)
# ---------------------------------------------------------------------------

async def enqueue(
    conn: AsyncConnection,
    *,
    installation_id: int,
    kind: str,
    payload: dict[str, Any],
    run_at: datetime | None = None,
) -> int | None:
    """Insert a job, or coalesce it into the pending job with the same serial key.

    Returns the id of the job that will carry the work, or ``None`` when the work
    was dropped because a pending job already covers it.
    """
    serial_key = serial_key_for(kind, installation_id, payload)
    for _ in range(5):
        async with conn.transaction():  # savepoint
            cur = await conn.execute(
                """
                INSERT INTO jobs (installation_id, kind, priority, serial_key, payload, run_at)
                VALUES (%s, %s, %s, %s, %s, COALESCE(%s, now()))
                ON CONFLICT (serial_key) WHERE status = 'pending' AND serial_key IS NOT NULL
                DO NOTHING
                RETURNING id
                """,
                (installation_id, kind, PRIORITY[kind], serial_key, Jsonb(payload), run_at),
            )
            row = await cur.fetchone()
        if row:
            return _id(row)

        cur = await conn.execute(
            "SELECT id, kind, payload FROM jobs"
            " WHERE serial_key = %s AND status = 'pending' FOR UPDATE",
            (serial_key,),
        )
        pending = await cur.fetchone()
        if pending is None:
            continue  # claimed between our insert and select: try the insert again
        return await _coalesce_new(conn, _get(pending), kind, payload)
    raise RuntimeError(f"could not enqueue {kind} for {serial_key}")


async def _coalesce_new(conn: AsyncConnection, pending: dict, kind: str, payload: dict
                        ) -> int | None:
    pid, pkind, ppayload = pending["id"], pending["kind"], pending["payload"]
    if kind == "review" and pkind == "review":
        await conn.execute(
            "UPDATE jobs SET payload = %s, attempts = 0, run_at = now(), last_error = NULL"
            " WHERE id = %s",
            (Jsonb(payload), pid),
        )
        return pid
    if kind == pkind and kind in MEMORY_KINDS:
        merged = {**ppayload, "merges": _merged(ppayload.get("merges", []),
                                                payload.get("merges", []))}
        await conn.execute("UPDATE jobs SET payload = %s WHERE id = %s", (Jsonb(merged), pid))
        return pid
    if kind == "repo_backfill" and pkind == "code_memory_update":
        await conn.execute(
            "UPDATE jobs SET kind = 'repo_backfill', priority = %s, payload = %s,"
            " attempts = 0, run_at = now(), last_error = NULL WHERE id = %s",
            (PRIORITY["repo_backfill"], Jsonb(payload), pid),
        )
        return pid
    if kind == pkind == "task_start":
        await conn.execute("UPDATE jobs SET payload = %s WHERE id = %s",
                           (Jsonb(merge_task_start(ppayload, payload)), pid))
        return pid
    # code_memory_update onto repo_backfill, or the same kind: the pending job covers it.
    return None


def merge_task_start(older: dict, newer: dict) -> dict:
    """Two triggers for one task become one run (task-orchestrator/spec.md §9).

    A real trigger wins over a notice, otherwise the earlier trigger is kept; feedback
    is combined, and a human trigger keeps its grant."""
    base = newer if older.get("trigger") == "notice" else older
    merged = dict(base)
    merged["feedback"] = _merged(older.get("feedback", []), newer.get("feedback", []))
    merged["human"] = bool(older.get("human")) or bool(newer.get("human"))
    if merged.get("trigger") != "notice":
        merged.pop("notice", None)
    return merged


async def cancel_pending(conn: AsyncConnection, *, installation_id: int,
                         serial_key: str | None = None, repo_id: int | None = None,
                         kind: str | None = None) -> int:
    """Delete pending jobs by serial key and/or repository (§4.2, §4.3)."""
    clauses, params = ["installation_id = %s", "status = 'pending'"], [installation_id]
    if serial_key is not None:
        clauses.append("serial_key = %s")
        params.append(serial_key)
    if repo_id is not None:
        clauses.append("payload->>'repo_id' = %s")
        params.append(str(repo_id))
    if kind is not None:
        clauses.append("kind = %s")
        params.append(kind)
    cur = await conn.execute(f"DELETE FROM jobs WHERE {' AND '.join(clauses)}", params)
    return cur.rowcount


# ---------------------------------------------------------------------------
# Fair-share claim (§5.3)
# ---------------------------------------------------------------------------

_CLAIM_SQL = """
WITH running_per_install AS (
    SELECT installation_id, count(*) AS cnt
    FROM jobs
    WHERE status = 'running'
    GROUP BY installation_id
),
candidate AS (
    SELECT j.id
    FROM jobs j
    JOIN installations i ON i.id = j.installation_id
    LEFT JOIN running_per_install r ON r.installation_id = j.installation_id
    WHERE j.status = 'pending'
      AND j.run_at <= now()
      AND i.status = 'active'
      AND (i.rate_limit_reset_at IS NULL OR i.rate_limit_reset_at <= now())
      AND COALESCE(r.cnt, 0) < COALESCE(
            (i.settings->'queue'->>'max_concurrent_per_install')::int,
            %(max_concurrent)s)
      AND (j.serial_key IS NULL OR NOT EXISTS (
            SELECT 1 FROM jobs s
            WHERE s.serial_key = j.serial_key AND s.status = 'running'))
    ORDER BY j.priority DESC, COALESCE(r.cnt, 0) ASC, j.run_at ASC
    FOR UPDATE OF j SKIP LOCKED
    LIMIT 1
)
UPDATE jobs j
SET status = 'running',
    locked_at = now(),
    locked_by = %(worker_id)s,
    lock_token = %(lock_token)s,
    attempts = attempts + 1
FROM candidate
WHERE j.id = candidate.id
RETURNING j.id, j.installation_id, j.kind, j.payload, j.attempts, j.max_attempts,
          j.lock_token, j.serial_key
"""


async def claim(conn: AsyncConnection, *, worker_id: str, max_concurrent: int) -> Job | None:
    """Claim the next job, or return ``None`` when nothing is runnable."""
    for _ in range(5):
        try:
            async with conn.transaction():
                cur = await conn.execute(
                    _CLAIM_SQL,
                    {"worker_id": worker_id, "lock_token": uuid.uuid4(),
                     "max_concurrent": max_concurrent},
                )
                row = await cur.fetchone()
        except errors.UniqueViolation:
            # Another worker claimed a job with the same serial key (§5.3).
            continue
        if row is None:
            return None
        return Job(**_get(row))
    return None


# ---------------------------------------------------------------------------
# Fenced state changes (§5.4)
# ---------------------------------------------------------------------------

async def heartbeat(conn: AsyncConnection, job: Job) -> None:
    cur = await conn.execute(
        "UPDATE jobs SET locked_at = now()"
        " WHERE id = %s AND lock_token = %s AND status = 'running'",
        (job.id, job.lock_token),
    )
    if cur.rowcount == 0:
        raise LeaseLost(job.id)


async def save_payload(conn: AsyncConnection, job: Job, payload: dict[str, Any]) -> None:
    """Checkpoint a running job's payload (e.g. a backfill cursor), fenced."""
    cur = await conn.execute(
        "UPDATE jobs SET payload = %s WHERE id = %s AND lock_token = %s AND status = 'running'",
        (Jsonb(payload), job.id, job.lock_token),
    )
    if cur.rowcount == 0:
        raise LeaseLost(job.id)
    job.payload = payload


async def complete(conn: AsyncConnection, job: Job) -> None:
    cur = await conn.execute(
        "UPDATE jobs SET status = 'done', finished_at = now(), locked_at = NULL"
        " WHERE id = %s AND lock_token = %s AND status = 'running'",
        (job.id, job.lock_token),
    )
    if cur.rowcount == 0:
        raise LeaseLost(job.id)


async def fail(conn: AsyncConnection, job: Job, error: str) -> str:
    """Record a failed attempt: retry with backoff, or move to ``dead``.

    Returns the job's resulting status.
    """
    if job.attempts >= job.max_attempts:
        await _dead(conn, job, error)
        return "dead"
    await requeue(conn, job, delay=backoff(job.attempts), error=error)
    return "pending"


async def requeue(conn: AsyncConnection, job: Job, *, delay: timedelta | None = None,
                  run_at: datetime | None = None, refund_attempt: bool = False,
                  error: str | None = None) -> None:
    """Return a running job to ``pending``.

    ``refund_attempt`` undoes the claim's increment (rate limits, spend deferral).
    When a pending job already holds the same serial key, this job is folded into
    it instead, because the unique index allows only one pending job per key.
    """
    if job.serial_key is not None:
        cur = await conn.execute(
            "SELECT id, kind, payload FROM jobs"
            " WHERE serial_key = %s AND status = 'pending' FOR UPDATE",
            (job.serial_key,),
        )
        pending = await cur.fetchone()
        if pending is not None:
            await _fold_into_pending(conn, job, _get(pending))
            await _finish_as_done(conn, job, error)
            return

    cur = await conn.execute(
        """
        UPDATE jobs
        SET status = 'pending', lock_token = NULL, locked_at = NULL, locked_by = NULL,
            run_at = COALESCE(%s, now() + %s),
            attempts = attempts - %s,
            last_error = COALESCE(%s, last_error)
        WHERE id = %s AND lock_token = %s AND status = 'running'
        """,
        (run_at, delay or timedelta(0), 1 if refund_attempt else 0, error,
         job.id, job.lock_token),
    )
    if cur.rowcount == 0:
        raise LeaseLost(job.id)


async def _fold_into_pending(conn: AsyncConnection, job: Job, pending: dict) -> None:
    """Fold an older (running) job's work into the newer pending job with its key."""
    pid, pkind, ppayload = pending["id"], pending["kind"], pending["payload"]
    if job.kind == pkind and job.kind in MEMORY_KINDS:
        merged = {**ppayload, "merges": _merged(job.payload.get("merges", []),
                                                ppayload.get("merges", []))}
        await conn.execute("UPDATE jobs SET payload = %s WHERE id = %s", (Jsonb(merged), pid))
    elif job.kind == "repo_backfill" and pkind == "code_memory_update":
        # Keep the backfill (and its checkpoint); it reads the branch head anyway.
        await conn.execute(
            "UPDATE jobs SET kind = 'repo_backfill', priority = %s, payload = %s WHERE id = %s",
            (PRIORITY["repo_backfill"], Jsonb(job.payload), pid),
        )
    elif job.kind == pkind == "task_start":
        await conn.execute("UPDATE jobs SET payload = %s WHERE id = %s",
                           (Jsonb(merge_task_start(job.payload, ppayload)), pid))
    # review: the pending job carries a newer head, so the old one is simply dropped.
    # code_memory_update onto repo_backfill, or any other same-kind pair: covered.


async def _finish_as_done(conn: AsyncConnection, job: Job, error: str | None) -> None:
    cur = await conn.execute(
        "UPDATE jobs SET status = 'done', finished_at = now(), locked_at = NULL,"
        " last_error = COALESCE(%s, last_error)"
        " WHERE id = %s AND lock_token = %s AND status = 'running'",
        (error, job.id, job.lock_token),
    )
    if cur.rowcount == 0:
        raise LeaseLost(job.id)


async def _dead(conn: AsyncConnection, job: Job, error: str) -> None:
    cur = await conn.execute(
        "UPDATE jobs SET status = 'dead', finished_at = now(), locked_at = NULL, last_error = %s"
        " WHERE id = %s AND lock_token = %s AND status = 'running'",
        (error, job.id, job.lock_token),
    )
    if cur.rowcount == 0:
        raise LeaseLost(job.id)
    if job.kind == "review":
        await conn.execute(
            "UPDATE pull_requests SET status = 'failed', error = %s, updated_at = now()"
            " WHERE id = %s AND installation_id = %s AND head_sha = %s",
            (error[:500], job.payload.get("pull_request_id"), job.installation_id,
             job.payload.get("head_sha")),
        )
    if job.kind == "task_start" and job.payload.get("task_id") is not None:
        # Infrastructure failures exhausted their attempts (task-orchestrator §11).
        await conn.execute(
            "UPDATE tasks SET status = 'failed', last_error = %s, updated_at = now()"
            " WHERE id = %s AND status IN ('queued', 'iterating', 'running')",
            (f"infrastructure: {error}"[:500], job.payload["task_id"]))
    log.warning("job dead", extra={"job_id": job.id, "kind": job.kind,
                                    "installation_id": job.installation_id})


# ---------------------------------------------------------------------------
# Maintenance (§5.4, §5.5)
# ---------------------------------------------------------------------------

async def reap_stale(conn: AsyncConnection, *, lease_timeout: timedelta) -> int:
    """Recover jobs whose lease expired. Returns the number reaped."""
    cur = await conn.execute(
        """
        SELECT id, installation_id, kind, payload, attempts, max_attempts, lock_token, serial_key
        FROM jobs
        WHERE status = 'running' AND locked_at < now() - %s
        FOR UPDATE SKIP LOCKED
        """,
        (lease_timeout,),
    )
    rows = await cur.fetchall()
    for row in rows:
        job = Job(**_get(row))
        async with conn.transaction():
            await fail(conn, job, "lease expired")
        log.warning("job lease expired", extra={"job_id": job.id, "kind": job.kind})
    return len(rows)


async def prune(conn: AsyncConnection, *, done_days: int, dead_days: int,
                delivery_days: int) -> dict[str, int]:
    done = await conn.execute(
        "DELETE FROM jobs WHERE status = 'done'"
        " AND finished_at < now() - make_interval(days => %s)",
        (done_days,),
    )
    dead = await conn.execute(
        "DELETE FROM jobs WHERE status = 'dead'"
        " AND finished_at < now() - make_interval(days => %s)",
        (dead_days,),
    )
    deliveries = await conn.execute(
        "DELETE FROM webhook_deliveries WHERE received_at < now() - make_interval(days => %s)",
        (delivery_days,),
    )
    return {"done": done.rowcount, "dead": dead.rowcount, "deliveries": deliveries.rowcount}


def _get(row: Any) -> dict:
    return row if isinstance(row, dict) else dict(row)


def _id(row: Any) -> int:
    return row["id"] if isinstance(row, dict) else row[0]
