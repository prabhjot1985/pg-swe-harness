"""Test fixtures.

Database tests need a disposable Postgres with pgvector, given by
``HARNESS_TEST_DATABASE_URL``; they are skipped when it is unset. The schema is
dropped and re-migrated once per session, and tables are truncated per test.
"""

from __future__ import annotations

import os
from decimal import Decimal

import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from harness.config import ModelPrice, Settings
from harness.db.migrate import migrate

TEST_DSN = os.environ.get("HARNESS_TEST_DATABASE_URL")

TABLES = [
    "audit_events", "installation_members", "portal_sessions", "installation_secrets",
    "task_run_events", "task_runs", "tasks",
    "jobs", "webhook_deliveries", "installation_usage_monthly", "finding_feedback", "reviews",
    "pull_requests", "agent_code_embeddings", "agent_wiki_knowledge", "repositories",
    "installations", "eval_runs", "eval_cases", "agent_wiki_candidates", "finding_labels",
]


@pytest.fixture(scope="session")
def dsn() -> str:
    if not TEST_DSN:
        pytest.skip("HARNESS_TEST_DATABASE_URL not set")
    with psycopg.connect(TEST_DSN, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
    migrate(TEST_DSN)
    return TEST_DSN


@pytest.fixture
def settings(dsn: str) -> Settings:
    return Settings(
        database_url=dsn,
        webhook_secret="test-secret",
        webhook_secret_previous="old-secret",
        admin_token="admin-token",
        pricing={"m": ModelPrice(input=Decimal("3"), cached_input=Decimal("0.3"),
                                 output=Decimal("15"), embedding=Decimal("0.02")),
                 "text-embedding-3-small": ModelPrice(embedding=Decimal("0.02"))},
        review_model="m",
        summary_model="m",
        github_app_slug="harness",
        review_mode="live",
        spend_default_ceiling_usd=Decimal("10"),
        spend_max_ceiling_usd=Decimal("100"),
        worker_id="test-worker",
        heartbeat_s=1,
    )


@pytest.fixture
def local_repo(tmp_path):
    from tests.fakes import LocalRepo

    return LocalRepo(tmp_path / "origin")


@pytest.fixture
async def pool(dsn: str):
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(f"TRUNCATE {', '.join(TABLES)} RESTART IDENTITY CASCADE")
    p = AsyncConnectionPool(dsn, kwargs={"row_factory": dict_row}, min_size=1, max_size=8,
                            open=False)
    await p.open()
    yield p
    await p.close()


@pytest.fixture
async def conn(pool):
    async with pool.connection() as c:
        yield c


async def make_installation(conn, iid: int = 1, *, status: str = "active",
                            settings: dict | None = None) -> None:
    from psycopg.types.json import Jsonb

    await conn.execute(
        "INSERT INTO installations (id, account_login, account_type, status, settings)"
        " VALUES (%s, %s, 'Organization', %s, %s)",
        (iid, f"org{iid}", status, Jsonb(settings or {})),
    )


async def make_repo(conn, repo_id: int = 100, iid: int = 1, *, active: bool = True) -> None:
    await conn.execute(
        "INSERT INTO repositories (id, installation_id, full_name, is_active, embedding_model)"
        " VALUES (%s, %s, %s, %s, 'text-embedding-3-small')",
        (repo_id, iid, f"org{iid}/repo{repo_id}", active),
    )


async def make_pr(conn, *, repo_id: int = 100, iid: int = 1, number: int = 1,
                  head: str = "h1", status: str = "pending") -> int:
    cur = await conn.execute(
        "INSERT INTO pull_requests (installation_id, repo_id, pr_number, base_ref, status,"
        " head_sha, base_sha) VALUES (%s, %s, %s, 'main', %s, %s, 'b1') RETURNING id",
        (iid, repo_id, number, status, head),
    )
    return (await cur.fetchone())["id"]
