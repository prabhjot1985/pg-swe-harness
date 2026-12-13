"""Webhook intake, operator API and the M0 exit path (spec.md §4, §10)."""

from __future__ import annotations

from decimal import Decimal

import httpx
import pytest

from harness import spend
from harness.api.app import create_app
from harness.worker import Worker
from tests import fixtures as fx
from tests.fakes import FakeGitHub, make_services

ADMIN = {"Authorization": "Bearer admin-token"}


@pytest.fixture
async def client(settings, pool):
    app = create_app(settings)
    await app.state.pool.open()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as c:
        yield c
    await app.state.pool.close()


async def send(client, payload, *, event, delivery, secret="test-secret"):
    body, headers = fx.signed(payload, event=event, delivery=delivery, secret=secret)
    return await client.post("/webhooks/github", content=body, headers=headers)


async def rows(conn, sql, *args):
    cur = await conn.execute(sql, args)
    return await cur.fetchall()


async def test_probes(client):
    assert (await client.get("/healthz")).json() == {"status": "ok"}
    assert (await client.get("/readyz")).status_code == 200


async def test_rejects_bad_signature(client, conn):
    r = await send(client, fx.installation_created(), event="installation", delivery="d1",
                   secret="wrong")
    assert r.status_code == 401
    assert await rows(conn, "SELECT 1 FROM webhook_deliveries") == []


async def test_previous_secret_accepted(client):
    r = await send(client, fx.installation_created(), event="installation", delivery="d1",
                   secret="old-secret")
    assert r.json()["outcome"] == "installation:created"


async def test_exit_criterion_pr_opened_to_completed_review(client, conn, pool, settings,
                                                            local_repo):
    """M0 exit: pull_request.opened -> review job -> worker claims and completes it."""
    base = local_repo.commit({"app.py": "def f():\n    return 1\n"}, "base")
    head = local_repo.commit({"app.py": "def f():\n    return 2\n"}, "change")
    services = make_services({"acme/widgets": local_repo})
    r = await send(client, fx.installation_created(), event="installation", delivery="d1")
    assert r.status_code == 200
    assert [x["kind"] for x in await rows(conn, "SELECT kind FROM jobs")] == ["repo_backfill"]

    opened = fx.pull_request("opened", head=head, base=base)
    r = await send(client, opened, event="pull_request", delivery="d2")
    assert r.json()["outcome"] == "review:enqueued"

    # Duplicate delivery is acknowledged and ignored.
    r = await send(client, opened, event="pull_request", delivery="d2")
    assert r.json()["outcome"] == "duplicate"

    worker = Worker(pool, settings, services=services)
    assert await worker.run_once()  # review first (priority 10)
    assert await worker.run_once()  # then the backfill
    assert not await worker.run_once()

    jobs = await rows(conn, "SELECT kind, status, attempts FROM jobs ORDER BY priority DESC")
    assert jobs == [{"kind": "review", "status": "done", "attempts": 1},
                    {"kind": "repo_backfill", "status": "done", "attempts": 1}]
    pr = (await rows(conn, "SELECT status, last_reviewed_sha FROM pull_requests"))[0]
    assert pr == {"status": "completed", "last_reviewed_sha": head}

    # Same head again: the gate ignores it.
    r = await send(client, fx.pull_request("synchronize", head=head, base=base),
                   event="pull_request", delivery="d3")
    assert r.json()["outcome"] == "gate:already_reviewed"


async def test_stale_review_does_not_publish(client, conn, pool, settings):
    await send(client, fx.installation_created(), event="installation", delivery="d1")
    await send(client, fx.pull_request("opened", head="h1"), event="pull_request", delivery="d2")
    # The PR moves on while the job waits; simulate by editing the PR row directly.
    await conn.execute("UPDATE pull_requests SET head_sha = 'h9'")
    await conn.commit()
    assert await Worker(pool, settings).run_once()
    pr = (await rows(conn, "SELECT status, last_reviewed_sha FROM pull_requests"))[0]
    assert pr["last_reviewed_sha"] is None


async def test_review_gate(client, conn):
    await send(client, fx.installation_created(), event="installation", delivery="d1")
    r = await send(client, fx.pull_request("opened", fork=True), event="pull_request",
                   delivery="d2")
    assert r.json()["outcome"] == "gate:fork_policy"
    pr = (await rows(conn, "SELECT status, error FROM pull_requests"))[0]
    assert pr == {"status": "skipped", "error": "fork_policy"}

    r = await send(client, fx.pull_request("edited", number=8), event="pull_request",
                   delivery="d3")
    assert r.json()["outcome"] == "ignored:pull_request.edited"


async def test_close_cancels_review_and_merge_enqueues_memory(client, conn):
    await send(client, fx.installation_created(), event="installation", delivery="d1")
    await send(client, fx.pull_request("opened"), event="pull_request", delivery="d2")
    r = await send(client, fx.pull_request("closed", merged=True), event="pull_request",
                   delivery="d3")
    assert r.json()["outcome"] == "pull_request:merged"
    kinds = sorted(x["kind"] for x in await rows(conn, "SELECT kind FROM jobs"))
    # code_memory_update coalesced into the pending backfill; the review was cancelled.
    assert kinds == ["repo_backfill", "wiki_memory_update"]
    pr = (await rows(conn, "SELECT status FROM pull_requests"))[0]
    assert pr["status"] == "closed"


async def test_lifecycle(client, conn):
    await send(client, fx.installation_created(), event="installation", delivery="d1")
    suspend = {"action": "suspend", "installation": {"id": 1}}
    await send(client, suspend, event="installation", delivery="d2")
    r = await send(client, fx.pull_request("opened"), event="pull_request", delivery="d3")
    assert r.json()["outcome"] == "ignored:suspended"

    archived = {"action": "archived", "installation": {"id": 1},
                "repository": {**fx.REPO, "archived": True}}
    unsuspend = {**fx.installation_created(), "action": "unsuspend"}
    await send(client, unsuspend, event="installation", delivery="d4")
    await send(client, archived, event="repository", delivery="d5")
    assert await rows(conn, "SELECT 1 FROM jobs WHERE status = 'pending'") == []
    repo = (await rows(conn, "SELECT is_active FROM repositories"))[0]
    assert repo["is_active"] is False

    unknown = {**fx.pull_request("opened"), "installation": {"id": 404}}
    r = await send(client, unknown, event="pull_request", delivery="d6")
    assert r.json()["outcome"] == "ignored:unknown_installation"

    await send(client, {"action": "deleted", "installation": {"id": 1}}, event="installation",
               delivery="d7")
    assert await rows(conn, "SELECT 1 FROM repositories") == []


async def test_spend_ceiling_skips_review(client, conn, pool, settings):
    await send(client, fx.installation_created(), event="installation", delivery="d1")
    await spend.record_usage(pool, settings, installation_id=1, model="m",
                             usage=spend.Usage(output_tokens=1_000_000))  # $15 > $10 ceiling
    await send(client, fx.pull_request("opened"), event="pull_request", delivery="d2")
    gh = FakeGitHub()
    worker = Worker(pool, settings, services=make_services({}, github=gh))
    await worker.run_once()  # review
    pr = (await rows(conn, "SELECT status, error FROM pull_requests"))[0]
    assert pr == {"status": "skipped", "error": "spend_ceiling"}
    usage = (await rows(conn, "SELECT spend_usd, ceiling_notified_at FROM"
                              " installation_usage_monthly"))[0]
    assert usage["spend_usd"] == Decimal("15") and usage["ceiling_notified_at"] is not None
    assert len(gh.issue_comments) == 1  # one notice per month

    await worker.run_once()  # backfill is deferred to next month without using an attempt
    job = (await rows(conn, "SELECT status, attempts, run_at FROM jobs"
                            " WHERE kind = 'repo_backfill'"))[0]
    assert job["status"] == "pending" and job["attempts"] == 0
    assert job["run_at"] == spend.next_month_start()


async def test_admin_api(client, conn, pool, settings):
    assert (await client.get("/admin/status")).status_code == 401
    await send(client, fx.installation_created(), event="installation", delivery="d1")

    status = (await client.get("/admin/status", headers=ADMIN)).json()
    inst = status["installations"][0]
    assert inst["queue"] == {"pending": 1}
    assert inst["repositories"][0]["embedding_status"] == "pending"
    assert inst["repositories"][0]["embeddings_count"] == 0
    assert Decimal(inst["spend"]["ceiling_usd"]) == Decimal("10")

    r = await client.put("/admin/installations/1/settings", headers=ADMIN,
                         json={"spend": {"ceiling_usd": 500}})
    assert r.status_code == 422
    r = await client.put("/admin/installations/1/settings", headers=ADMIN,
                         json={"nope": {}})
    assert r.status_code == 422
    r = await client.put("/admin/installations/1/settings", headers=ADMIN,
                         json={"spend": {"ceiling_usd": 50}})
    assert r.status_code == 200
    report = (await client.get("/admin/spend", headers=ADMIN)).json()
    assert Decimal(report["installations"][0]["ceiling_usd"]) == Decimal("50")

    # Kill a job, then retry it.
    await conn.execute("UPDATE jobs SET status = 'dead', last_error = 'x'")
    await conn.commit()
    dead = (await client.get("/admin/jobs?status=dead", headers=ADMIN)).json()["jobs"]
    assert len(dead) == 1
    r = await client.post(f"/admin/jobs/{dead[0]['id']}/retry", headers=ADMIN)
    assert r.json()["status"] == "pending"
    r = await client.post(f"/admin/jobs/{dead[0]['id']}/retry", headers=ADMIN)
    assert r.status_code == 409

    # Bulk retry dead repo_backfill jobs skips duplicates sharing the same serial_key.
    await conn.execute(
        "INSERT INTO jobs (installation_id, kind, priority, serial_key, payload, status,"
        " last_error) VALUES (1, 'repo_backfill', 1, 'code:100', '{\"repo_id\": 100}',"
        " 'dead', 'err1'), (1, 'repo_backfill', 1, 'code:200', '{\"repo_id\": 200}',"
        " 'dead', 'err2')"
    )
    await conn.commit()
    bulk = await client.post("/admin/jobs/retry-dead?kind=repo_backfill", headers=ADMIN)
    assert bulk.status_code == 200
    assert bulk.json()["retried"] == 1
    assert len(bulk.json()["job_ids"]) == 1
    still_dead = (await client.get("/admin/jobs?status=dead", headers=ADMIN)).json()["jobs"]
    assert len(still_dead) == 1 and still_dead[0]["serial_key"] == "code:100"
