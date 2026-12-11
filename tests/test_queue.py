"""Job queue: coalescing, fair-share claim, fencing, retries and maintenance (spec.md §5)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from harness.jobs import queue
from harness.jobs.queue import LeaseLost
from tests.conftest import make_installation, make_pr, make_repo


async def _job(conn, job_id):
    cur = await conn.execute("SELECT * FROM jobs WHERE id = %s", (job_id,))
    return await cur.fetchone()


async def _claim(conn, worker="w1", max_concurrent=3):
    return await queue.claim(conn, worker_id=worker, max_concurrent=max_concurrent)


@pytest.fixture
async def tenant(conn):
    await make_installation(conn, 1)
    await make_repo(conn, 100, 1)


def review(head="h1", pr=1):
    return {"repo_id": 100, "pr_number": pr, "pull_request_id": 1, "head_sha": head}


async def test_review_coalesces_to_latest_head(conn, tenant):
    a = await queue.enqueue(conn, installation_id=1, kind="review", payload=review("h1"))
    b = await queue.enqueue(conn, installation_id=1, kind="review", payload=review("h2"))
    assert a == b
    job = await _job(conn, a)
    assert job["payload"]["head_sha"] == "h2" and job["priority"] == 10


async def test_memory_merges_append(conn, tenant):
    p1 = {"repo_id": 100, "merges": [{"pr_number": 1}]}
    p2 = {"repo_id": 100, "merges": [{"pr_number": 2}]}
    a = await queue.enqueue(conn, installation_id=1, kind="code_memory_update", payload=p1)
    await queue.enqueue(conn, installation_id=1, kind="code_memory_update", payload=p2)
    await queue.enqueue(conn, installation_id=1, kind="code_memory_update", payload=p2)
    assert (await _job(conn, a))["payload"]["merges"] == [{"pr_number": 1}, {"pr_number": 2}]


async def test_backfill_and_code_memory_coalescing(conn, tenant):
    mem = {"repo_id": 100, "merges": [{"pr_number": 1}]}
    a = await queue.enqueue(conn, installation_id=1, kind="code_memory_update", payload=mem)
    b = await queue.enqueue(conn, installation_id=1, kind="repo_backfill", payload={"repo_id": 100})
    assert a == b
    job = await _job(conn, a)
    assert job["kind"] == "repo_backfill" and job["priority"] == 1
    # A code update onto a pending backfill is a no-op.
    assert await queue.enqueue(conn, installation_id=1, kind="code_memory_update",
                               payload=mem) is None
    assert (await _job(conn, a))["kind"] == "repo_backfill"


async def test_claim_priority_and_serial_keys(conn, tenant):
    await queue.enqueue(conn, installation_id=1, kind="repo_backfill", payload={"repo_id": 100})
    rid = await queue.enqueue(conn, installation_id=1, kind="review", payload=review())
    first = await _claim(conn)
    assert first.id == rid and first.attempts == 1
    # A new head for the same PR waits while the review runs.
    await queue.enqueue(conn, installation_id=1, kind="review", payload=review("h2"))
    second = await _claim(conn)
    assert second.kind == "repo_backfill"
    assert await _claim(conn) is None


async def test_fair_share_and_caps(conn):
    await make_installation(conn, 1)
    await make_installation(conn, 2, settings={"queue": {"max_concurrent_per_install": 1}})
    await make_repo(conn, 100, 1)
    await make_repo(conn, 200, 2)
    for n in range(3):
        await queue.enqueue(conn, installation_id=1, kind="review",
                            payload={"repo_id": 100, "pr_number": n, "head_sha": "x"})
        await queue.enqueue(conn, installation_id=2, kind="review",
                            payload={"repo_id": 200, "pr_number": n, "head_sha": "x"})
    claimed = [await _claim(conn) for _ in range(4)]
    tenants = [j.installation_id for j in claimed if j]
    # Tenant 2 is capped at one running job; tenant 1 at the default 3.
    assert sorted(tenants) == [1, 1, 1, 2]


async def test_claim_skips_suspended_and_rate_limited(conn):
    await make_installation(conn, 1, status="suspended")
    await make_installation(conn, 2)
    await make_repo(conn, 100, 1)
    await make_repo(conn, 200, 2)
    await conn.execute(
        "UPDATE installations SET rate_limit_reset_at = now() + interval '1 hour' WHERE id = 2")
    await queue.enqueue(conn, installation_id=1, kind="repo_backfill", payload={"repo_id": 100})
    await queue.enqueue(conn, installation_id=2, kind="repo_backfill", payload={"repo_id": 200})
    assert await _claim(conn) is None


async def test_fencing(conn, tenant):
    await queue.enqueue(conn, installation_id=1, kind="repo_backfill", payload={"repo_id": 100})
    job = await _claim(conn)
    await conn.execute("UPDATE jobs SET lock_token = gen_random_uuid() WHERE id = %s", (job.id,))
    with pytest.raises(LeaseLost):
        await queue.heartbeat(conn, job)
    with pytest.raises(LeaseLost):
        await queue.complete(conn, job)


async def test_fail_backoff_then_dead_marks_pr_failed(conn, tenant):
    pr_id = await make_pr(conn, head="h1")
    payload = {**review("h1"), "pull_request_id": pr_id}
    jid = await queue.enqueue(conn, installation_id=1, kind="review", payload=payload)
    for attempt in (1, 2):
        job = await _claim(conn)
        assert job.attempts == attempt
        assert await queue.fail(conn, job, "boom") == "pending"
        row = await _job(conn, jid)
        assert row["lock_token"] is None and row["last_error"] == "boom"
        await conn.execute("UPDATE jobs SET run_at = now() WHERE id = %s", (jid,))
    job = await _claim(conn)
    assert await queue.fail(conn, job, "boom") == "dead"
    cur = await conn.execute("SELECT status, error FROM pull_requests WHERE id = %s", (pr_id,))
    assert await cur.fetchone() == {"status": "failed", "error": "boom"}


async def test_requeue_refund_and_fold_into_pending(conn, tenant):
    mem = {"repo_id": 100, "merges": [{"pr_number": 1}]}
    await queue.enqueue(conn, installation_id=1, kind="code_memory_update", payload=mem)
    job = await _claim(conn)
    pending = await queue.enqueue(conn, installation_id=1, kind="code_memory_update",
                                  payload={"repo_id": 100, "merges": [{"pr_number": 2}]})
    await queue.requeue(conn, job, refund_attempt=True, error="rate_limited")
    assert (await _job(conn, job.id))["status"] == "done"
    merges = (await _job(conn, pending))["payload"]["merges"]
    assert merges == [{"pr_number": 1}, {"pr_number": 2}]


async def test_requeue_refunds_attempt(conn, tenant):
    await queue.enqueue(conn, installation_id=1, kind="repo_backfill", payload={"repo_id": 100})
    job = await _claim(conn)
    await queue.requeue(conn, job, refund_attempt=True, delay=timedelta(hours=1))
    row = await _job(conn, job.id)
    assert row["status"] == "pending" and row["attempts"] == 0


async def test_reaper(conn, tenant):
    await queue.enqueue(conn, installation_id=1, kind="repo_backfill", payload={"repo_id": 100})
    job = await _claim(conn)
    await conn.execute("UPDATE jobs SET locked_at = now() - interval '10 minutes'")
    async with conn.transaction():
        assert await queue.reap_stale(conn, lease_timeout=timedelta(minutes=5)) == 1
    row = await _job(conn, job.id)
    assert row["status"] == "pending" and row["lock_token"] is None
    assert row["last_error"] == "lease expired"


async def test_reaper_drops_stale_review_when_newer_is_pending(conn, tenant):
    await queue.enqueue(conn, installation_id=1, kind="review", payload=review("h1"))
    job = await _claim(conn)
    newer = await queue.enqueue(conn, installation_id=1, kind="review", payload=review("h2"))
    await conn.execute("UPDATE jobs SET locked_at = now() - interval '10 minutes'"
                       " WHERE id = %s", (job.id,))
    async with conn.transaction():
        await queue.reap_stale(conn, lease_timeout=timedelta(minutes=5))
    assert (await _job(conn, job.id))["status"] == "done"
    assert (await _job(conn, newer))["status"] == "pending"


async def test_prune(conn, tenant):
    await conn.execute(
        """INSERT INTO jobs (installation_id, kind, priority, payload, status, finished_at) VALUES
           (1, 'wiki_reembed', 1, '{}', 'done', now() - interval '8 days'),
           (1, 'wiki_reembed', 1, '{}', 'done', now() - interval '1 day'),
           (1, 'wiki_reembed', 1, '{}', 'dead', now() - interval '8 days'),
           (1, 'wiki_reembed', 1, '{}', 'dead', now() - interval '31 days')""")
    await conn.execute("INSERT INTO webhook_deliveries (delivery_id, event, received_at)"
                       " VALUES ('old', 'ping', now() - interval '8 days'), ('new', 'ping', now())")
    counts = await queue.prune(conn, done_days=7, dead_days=30, delivery_days=7)
    assert counts == {"done": 1, "dead": 1, "deliveries": 1}
