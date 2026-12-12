"""M3 Tenant Portal, Auth/RBAC, BYOK secrets, per-repo settings, and live SSE tests."""

from __future__ import annotations

import json
from decimal import Decimal
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from cryptography.exceptions import InvalidTag
from psycopg.types.json import Jsonb

from harness import secrets_store, tenant_settings
from harness.api.app import create_app
from harness.config import ModelPrice, Settings
from harness.gateway.app import create_gateway
from tests.conftest import make_installation, make_pr, make_repo


@pytest.fixture
def portal_settings(dsn: str) -> Settings:
    return Settings(
        database_url=dsn,
        webhook_secret="test-secret",
        admin_token="admin-token",
        secrets_key="test-secrets-key",
        session_secret="test-session-secret",
        portal_url="http://localhost:3000",
        github_app_slug="pg-swe-harness",
        github_oauth_client_id="client-123",
        github_oauth_client_secret="secret-456",
        pricing={
            "m": ModelPrice(
                input=Decimal("3"),
                cached_input=Decimal("0.3"),
                output=Decimal("15"),
                embedding=Decimal("0.02"),
            ),
            "gemini-4-neon": ModelPrice(
                input=Decimal("3"),
                cached_input=Decimal("0.15"),
                output=Decimal("15"),
            ),
            "gemini-4-hydrogen": ModelPrice(
                input=Decimal("1.5"),
                cached_input=Decimal("0.075"),
                output=Decimal("7.5"),
            ),
            "text-embedding-3-small": ModelPrice(embedding=Decimal("0.02")),
        },
        review_model="m",
        summary_model="m",
        agent_runner="gemini",
        agent_model="gemini-4-neon",
        agent_max_turns=100,
        agent_thinking_budget=8192,
        spend_default_ceiling_usd=Decimal("20"),
        spend_max_ceiling_usd=Decimal("100"),
    )


def _mock_github_oauth() -> httpx.MockTransport:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/login/oauth/access_token":
            return httpx.Response(200, json={"access_token": "gho_user_token"})
        if req.url.path == "/user":
            return httpx.Response(
                200,
                json={"id": 42, "login": "alice", "avatar_url": "https://avatars.example/alice"},
            )
        if req.url.path == "/user/installations":
            return httpx.Response(
                200,
                json={
                    "installations": [
                        {"id": 1, "account": {"id": 42, "login": "alice", "type": "User"}},
                        {"id": 2, "account": {"id": 200, "login": "acme", "type": "Organization"}},
                        {"id": 3, "account": {"id": 300, "login": "other", "type": "Organization"}},
                    ]
                },
            )
        if req.url.path == "/user/memberships/orgs/acme":
            return httpx.Response(200, json={"role": "admin", "state": "active"})
        if req.url.path == "/user/memberships/orgs/other":
            return httpx.Response(200, json={"role": "member", "state": "active"})
        if req.url.path == "/user/installations/3/repositories":
            return httpx.Response(
                200,
                json={
                    "repositories": [{"full_name": "other/repo", "permissions": {"admin": False}}]
                },
            )
        return httpx.Response(404)

    return httpx.MockTransport(handler)


@pytest.fixture
async def app_client(portal_settings, pool):
    app = create_app(portal_settings)
    app.state.oauth_http_client = httpx.AsyncClient(transport=_mock_github_oauth())
    await app.state.pool.open()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", follow_redirects=False
    ) as c:
        yield app, c
    await app.state.oauth_http_client.aclose()
    await app.state.pool.close()


# ---------------------------------------------------------------------------
# Secrets store & per-repo model tiering
# ---------------------------------------------------------------------------

async def test_secrets_store_roundtrip_and_aad(portal_settings, conn):
    await make_installation(conn, 1)
    blob = secrets_store.encrypt_secret(
        portal_settings, "sk-ant-1234567890", aad=b"install:1:provider:anthropic"
    )
    assert b"sk-ant-1234567890" not in blob
    assert (
        secrets_store.decrypt_secret(portal_settings, blob, aad=b"install:1:provider:anthropic")
        == "sk-ant-1234567890"
    )
    with pytest.raises(InvalidTag):
        secrets_store.decrypt_secret(portal_settings, blob, aad=b"install:2:provider:anthropic")

    meta = await secrets_store.set_provider_key(
        conn, portal_settings, 1, "gemini", "AIzaSy-secret-9876", "alice"
    )
    assert meta["configured"] is True
    assert meta["hint"] == "••••9876"
    assert (
        await secrets_store.get_provider_key(conn, portal_settings, 1, "gemini")
        == "AIzaSy-secret-9876"
    )
    assert await secrets_store.get_provider_key(conn, portal_settings, 1, "openai") is None
    listed = await secrets_store.list_provider_keys(conn, 1)
    assert [x["configured"] for x in listed] == [False, True, False]
    assert await secrets_store.delete_provider_key(conn, 1, "gemini") is True
    assert await secrets_store.get_provider_key(conn, portal_settings, 1, "gemini") is None


def test_per_repo_model_tiering_and_caps(portal_settings):
    overrides = {
        "review": {"mode": "shadow", "model": "m"},
        "agent": {
            "runner": "gemini",
            "model": "gemini-4-neon",
            "max_turns": 80,
            "thinking_budget": 4096,
        },
        "task": {"enabled_repos": ["org1/fast"], "max_usd_per_run": 4},
        "repos": {
            "org1/fast": {
                "review_mode": "live",
                "review_model": "gemini-4-neon",
                "agent_model": "gemini-4-hydrogen",
                "agent_max_turns": 40,
                "thinking_budget": 1024,
                "max_usd_per_run": 2,
            }
        },
    }
    ag_default = tenant_settings.agent_settings(
        portal_settings, overrides, repo_full_name="org1/other"
    )
    assert ag_default.review_mode == "shadow"
    assert ag_default.review_model == "m"

    ag_fast = tenant_settings.agent_settings(portal_settings, overrides, repo_full_name="org1/fast")
    assert ag_fast.review_mode == "live"
    assert ag_fast.review_model == "gemini-4-neon"

    ts_default = tenant_settings.task_settings(
        portal_settings, overrides, repo_full_name="org1/other"
    )
    assert ts_default.model == "gemini-4-neon"
    assert ts_default.max_turns == 80
    assert ts_default.thinking_budget == 4096

    ts_fast = tenant_settings.task_settings(portal_settings, overrides, repo_full_name="org1/fast")
    assert ts_fast.model == "gemini-4-hydrogen"
    assert ts_fast.max_turns == 40
    assert ts_fast.thinking_budget == 1024
    assert ts_fast.max_usd_per_run == Decimal("2")


# ---------------------------------------------------------------------------
# Gateway BYOK & thinking tokens / thinking budget
# ---------------------------------------------------------------------------

async def test_gateway_byok_and_thinking_budget(portal_settings, pool, conn, monkeypatch):
    await make_installation(conn, 1)
    await make_repo(conn, 100, 1)
    cur = await conn.execute(
        "INSERT INTO tasks (installation_id, repo_id, source, source_key, source_url,"
        " requested_by, title, spec) VALUES (1, 100, 'github_issue', 'org1/repo100#1', '',"
        " 'alice', 'Fix bug', '{}') RETURNING id"
    )
    task_id = (await cur.fetchone())["id"]
    import hashlib

    tok = "run-tok-byok"
    await conn.execute(
        "INSERT INTO task_runs (installation_id, task_id, iteration, attempt, trigger, runner,"
        " runner_version, model, sandbox_provider, base_sha, start_sha, run_token_hash,"
        " run_spec, budget_usd, deadline_at)"
        " VALUES (1, %s, 0, 0, 'intake', 'gemini', '1', 'gemini-4-neon', 'docker', 'b', 'b',"
        " %s, %s, 2.0, now() + interval '1 hour')",
        (task_id, hashlib.sha256(tok.encode()).hexdigest(), Jsonb({"thinking_budget": 512})),
    )
    await secrets_store.set_provider_key(
        conn, portal_settings, 1, "gemini", "tenant-byok-gem-key", "alice"
    )
    await conn.commit()

    monkeypatch.setenv("GEMINI_API_KEY", "host-gemini-key")
    seen = []

    def upstream(req: httpx.Request) -> httpx.Response:
        seen.append((req.headers.get("x-goog-api-key"), json.loads(req.content)))
        return httpx.Response(
            200,
            json={
                "modelVersion": "gemini-4-neon",
                "candidates": [{"content": {"parts": [{"text": "done"}]}}],
                "usageMetadata": {
                    "promptTokenCount": 100,
                    "cachedContentTokenCount": 40,
                    "candidatesTokenCount": 20,
                    "thoughtsTokenCount": 15,
                },
            },
        )

    gw = create_gateway(
        portal_settings,
        pool=pool,
        client=httpx.AsyncClient(transport=httpx.MockTransport(upstream)),
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=gw), base_url="http://gw") as c:
        r = await c.post(
            "/gemini/v1beta/models/gemini-4-neon:generateContent",
            headers={"x-goog-api-key": tok},
            json={"contents": [], "generationConfig": {"thinkingConfig": {"thinkingBudget": 4096}}},
        )
        assert r.status_code == 200
    assert seen[0][0] == "tenant-byok-gem-key"
    assert seen[0][1]["generationConfig"]["thinkingConfig"]["thinkingBudget"] == 512

    row = (
        await (await conn.execute("SELECT thinking_tokens, token_usage FROM task_runs")).fetchall()
    )[0]
    assert row["thinking_tokens"] == 15
    assert row["token_usage"]["output"] == 35


# ---------------------------------------------------------------------------
# Auth, GitHub OAuth & Installation-scoped RBAC
# ---------------------------------------------------------------------------

async def test_operator_and_github_oauth_rbac(app_client, conn):
    _, c = app_client
    await make_installation(conn, 1)
    await make_installation(conn, 2)
    await make_installation(conn, 3)
    await conn.commit()

    # Unauthenticated
    assert (await c.get("/api/portal/installations")).status_code == 401
    cfg = (await c.get("/api/portal/config")).json()
    assert cfg["oauth_enabled"] is True
    assert "gemini-4-neon" in cfg["available_models"]

    # Bad operator token rejected
    assert (await c.post("/auth/operator", json={"token": "wrong"})).status_code == 401

    # Valid operator login sees all installations
    r = await c.post("/auth/operator", json={"token": "admin-token"})
    assert r.status_code == 200
    assert r.json()["user"]["is_operator"] is True
    me = (await c.get("/auth/me")).json()
    assert me["authenticated"] is True
    assert len(me["installations"]) == 3
    assert (await c.get("/api/portal/installations/3/overview")).status_code == 200
    await c.post("/auth/logout")
    assert (await c.get("/api/portal/installations")).status_code == 401

    # GitHub OAuth login scopes user to installations 1 (User) and 2 (Org admin), not 3
    login_resp = await c.get("/auth/github/login")
    assert login_resp.status_code == 302
    state = parse_qs(urlparse(login_resp.headers["location"]).query)["state"][0]
    cb_resp = await c.get(f"/auth/github/callback?code=abc&state={state}")
    assert cb_resp.status_code == 302

    me = (await c.get("/auth/me")).json()
    assert me["user"]["login"] == "alice"
    assert [i["id"] for i in me["installations"]] == [1, 2]
    assert (await c.get("/api/portal/installations/2/overview")).status_code == 200
    assert (await c.get("/api/portal/installations/3/overview")).status_code == 403
    patch_resp = await c.patch(
        "/api/portal/installations/3/settings", json={"review": {"mode": "live"}}
    )
    assert patch_resp.status_code == 403


# ---------------------------------------------------------------------------
# Portal workflows: Overview, Re-index, Settings PATCH, Tasks + SSE, Wiki, Shadow
# ---------------------------------------------------------------------------

async def test_portal_workflows_end_to_end(app_client, conn):
    _, c = app_client
    await make_installation(
        conn,
        1,
        settings={"review": {"mode": "shadow"}, "task": {"enabled_repos": ["org1/repo100"]}},
    )
    await make_repo(conn, 100, 1)
    await conn.execute(
        "INSERT INTO agent_code_embeddings (installation_id, repo_id, file_path,"
        " functional_summary, embedding_model) VALUES (1, 100, 'app.py', 'main app', 'm')"
    )
    await conn.execute(
        "INSERT INTO jobs (installation_id, kind, priority, payload, status, attempts, last_error)"
        " VALUES (1, 'review', 10, '{}', 'dead', 3, 'timeout')"
    )
    pr_id = await make_pr(conn, repo_id=100, iid=1, number=7, head="h7")
    await conn.execute(
        "INSERT INTO reviews (installation_id, pull_request_id, head_sha, prompt_version,"
        " model, findings, is_shadow, cost_usd)"
        " VALUES (1, %s, 'h7', 'review-v1', 'm', %s, true, 0.05)",
        (
            pr_id,
            Jsonb([
                {
                    "finding_id": "f1",
                    "file": "app.py",
                    "line_start": 1,
                    "line_end": 2,
                    "side": "RIGHT",
                    "category": "bug",
                    "severity": "high",
                    "title": "Null check",
                    "body": "Missing check",
                    "cited_rule_ids": [],
                }
            ]),
        ),
    )
    cur = await conn.execute(
        "INSERT INTO tasks (installation_id, repo_id, source, source_key, source_url,"
        " requested_by, title, spec, status, spend_usd)"
        " VALUES (1, 100, 'github_issue', 'org1/repo100#12', 'https://gh/12', 'alice',"
        " 'Implement feature', '{}', 'running', 0.25) RETURNING id"
    )
    task_id = (await cur.fetchone())["id"]
    import hashlib

    run_tok = "live-run-token"
    cur = await conn.execute(
        "INSERT INTO task_runs (installation_id, task_id, iteration, attempt, trigger, runner,"
        " runner_version, model, sandbox_provider, base_sha, start_sha, status, run_token_hash,"
        " run_spec, budget_usd, cost_usd, thinking_tokens, token_usage, deadline_at)"
        " VALUES (1, %s, 0, 0, 'intake', 'gemini', '1', 'gemini-4-neon', 'docker', 'b', 'b',"
        " 'running', %s, '{}', 3.0, 0.25, 20, %s, now() + interval '1 hour') RETURNING id",
        (
            task_id,
            hashlib.sha256(run_tok.encode()).hexdigest(),
            Jsonb({"input": 1000, "cached_input": 800, "output": 100, "calls": 2}),
        ),
    )
    run_id = (await cur.fetchone())["id"]
    await conn.commit()

    assert (await c.post("/auth/operator", json={"token": "admin-token"})).status_code == 200

    # 1. Overview & Re-index & Dead job retry
    ov = (await c.get("/api/portal/installations/1/overview")).json()
    assert ov["repositories"][0]["indexed_files"] == 1
    assert ov["tasks"]["runs"]["thinking_tokens"] == 20
    assert ov["tasks"]["runs"]["visible_output_tokens"] == 80
    assert ov["tasks"]["runs"]["cache_hit_rate"] == 0.8
    assert len(ov["dead_jobs"]) == 1

    reindex = await c.post("/api/portal/installations/1/repositories/100/reindex")
    assert reindex.status_code == 200 and reindex.json()["embedding_status"] == "pending"

    dead_id = ov["dead_jobs"][0]["id"]
    assert (await c.post(f"/api/portal/installations/1/jobs/{dead_id}/retry")).status_code == 200

    # 2. Settings PATCH preserves unrelated overrides and validates per-repo tiering
    patched = await c.patch(
        "/api/portal/installations/1/settings",
        json={
            "repos": {
                "org1/repo100": {"agent_model": "gemini-4-hydrogen", "agent_max_turns": 50}
            }
        },
    )
    assert patched.status_code == 200
    assert patched.json()["settings"]["task"]["enabled_repos"] == ["org1/repo100"]
    assert patched.json()["settings"]["repos"]["org1/repo100"]["agent_model"] == "gemini-4-hydrogen"

    # 3. BYOK secrets via portal API (plaintext never exposed)
    put_sec = await c.put(
        "/api/portal/installations/1/secrets/anthropic", json={"api_key": "sk-ant-9999"}
    )
    assert put_sec.status_code == 200
    secs = (await c.get("/api/portal/installations/1/secrets")).json()["secrets"]
    assert any(s["provider"] == "anthropic" and s["hint"] == "••••9999" for s in secs)
    assert "sk-ant-9999" not in json.dumps(secs)

    # 4. Sandbox heartbeat telemetry + SSE stream + Stop + Retry
    hb = await c.post(
        f"/task-runs/{run_id}/heartbeat",
        headers={"Authorization": f"Bearer {run_tok}"},
        json={"phase": "running", "message": "Tool: edit_file", "log_tail": "editing app.py"},
    )
    assert hb.status_code == 200

    sse = await c.get(f"/api/portal/installations/1/tasks/{task_id}/stream?once=1")
    assert sse.status_code == 200
    assert "event: snapshot" in sse.text
    assert "event: run_event" in sse.text
    assert "Tool: edit_file" in sse.text

    stop_r = await c.post(f"/api/portal/installations/1/tasks/{task_id}/cancel")
    assert stop_r.status_code == 200 and stop_r.json()["outcome"] == "task:cancelled"

    retry_r = await c.post(f"/api/portal/installations/1/tasks/{task_id}/retry")
    assert retry_r.status_code == 200 and retry_r.json()["status"] == "queued"

    # 5. Wiki seed / deprecate + candidate dismiss
    seeded = await c.post(
        "/api/portal/installations/1/wiki/rules",
        json={"repo_id": 100, "topic_category": "testing", "rule_description": "Always run pytest"},
    )
    assert seeded.status_code == 200
    rule_id = seeded.json()["rule_id"]
    rules = (await c.get("/api/portal/installations/1/wiki/rules")).json()["rules"]
    assert len(rules) == 1 and rules[0]["repo_full_name"] == "org1/repo100"
    dep_resp = await c.patch(
        f"/api/portal/installations/1/wiki/rules/{rule_id}", json={"action": "deprecate"}
    )
    assert dep_resp.status_code == 200

    # 6. Shadow review labelling & promote-live preserves settings
    shadow = (await c.get("/api/portal/installations/1/reviews/shadow")).json()["reviews"]
    assert len(shadow) == 1
    rv_id = shadow[0]["review_id"]
    assert (
        await c.put(
            f"/api/portal/installations/1/reviews/{rv_id}/findings/f1/label",
            json={"verdict": "valid", "note": "good catch"},
        )
    ).status_code == 200
    rep = (await c.get("/api/portal/installations/1/reviews/shadow/report")).json()
    assert rep["configs"][0]["valid"] == 1
    promoted = await c.post("/api/portal/installations/1/reviews/promote-live")
    assert promoted.status_code == 200
    assert promoted.json()["settings"]["review"]["mode"] == "live"
    assert promoted.json()["settings"]["task"]["enabled_repos"] == ["org1/repo100"]
