"""Portal authentication (GitHub OAuth + Local Operator Token) and installation RBAC."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from harness import secrets_store
from harness.config import Settings
from harness.log import audit

router = APIRouter(prefix="/auth")

SESSION_COOKIE = "harness_session"
OAUTH_STATE_COOKIE = "harness_oauth_state"


class PortalActor(BaseModel):
    auth_kind: Literal["github", "operator"]
    login: str
    avatar_url: str | None = None
    is_operator: bool = False
    installation_ids: tuple[int, ...] = ()
    session_id: int | None = None
    request_id: str = ""


class OperatorLoginBody(BaseModel):
    token: str = Field(min_length=1, max_length=500)


def oauth_enabled(settings: Settings) -> bool:
    return bool(
        settings.github_oauth_client_id
        and settings.github_oauth_client_secret.get_secret_value()
    )


def operator_login_enabled(settings: Settings) -> bool:
    return bool(settings.admin_token.get_secret_value())


def install_url_for(settings: Settings) -> str | None:
    if not settings.github_app_slug:
        return None
    base = settings.github_oauth_base_url.rstrip("/")
    return f"{base}/apps/{settings.github_app_slug}/installations/new"


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _safe_next(path: str | None) -> str:
    if path and path.startswith("/") and not path.startswith("//"):
        return path
    return "/"


def _cookie_secure(request: Request) -> bool:
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    return proto == "https"


def _oauth_client(request: Request) -> httpx.AsyncClient:
    client = getattr(request.app.state, "oauth_http_client", None)
    if client is None:
        client = httpx.AsyncClient(timeout=15)
        request.app.state.oauth_http_client = client
        request.app.state._owns_oauth_http_client = True
    return client


async def fetch_admin_installations(
    client: httpx.AsyncClient, settings: Settings, user_token: str
) -> tuple[dict[str, Any], list[int]]:
    """Fetch the GitHub user profile and the installations they admin."""
    api = settings.github_api_base_url.rstrip("/")
    headers = {
        "Authorization": f"Bearer {user_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    user_resp = await client.get(f"{api}/user", headers=headers)
    if user_resp.status_code >= 400:
        raise HTTPException(401, "failed to verify GitHub user token")
    user = user_resp.json()

    inst_resp = await client.get(f"{api}/user/installations?per_page=100", headers=headers)
    if inst_resp.status_code >= 400:
        raise HTTPException(502, "failed to fetch GitHub App installations")
    installations = inst_resp.json().get("installations") or []

    admin_ids: list[int] = []
    org_cache: dict[str, bool] = {}
    for inst in installations:
        iid = inst.get("id")
        if not isinstance(iid, int):
            continue
        account = inst.get("account") or {}
        acct_type = account.get("type")
        if acct_type == "User" and account.get("id") == user.get("id"):
            admin_ids.append(iid)
            continue
        if acct_type == "Organization" and account.get("login"):
            org = account["login"]
            if org not in org_cache:
                mem = await client.get(f"{api}/user/memberships/orgs/{org}", headers=headers)
                if mem.status_code == 200:
                    data = mem.json()
                    org_cache[org] = (
                        data.get("role") == "admin" and data.get("state") == "active"
                    )
                else:
                    org_cache[org] = False
            if org_cache[org]:
                admin_ids.append(iid)
                continue
        repos_resp = await client.get(
            f"{api}/user/installations/{iid}/repositories?per_page=5", headers=headers
        )
        if repos_resp.status_code == 200:
            repos = repos_resp.json().get("repositories") or []
            if any((r.get("permissions") or {}).get("admin") for r in repos):
                admin_ids.append(iid)

    return user, sorted(set(admin_ids))


def _session_aad(session_token_hash: str) -> bytes:
    return f"portal_session:{session_token_hash}".encode()


def _encrypt_optional_token(settings: Settings, raw_token: str, token_hash: str) -> bytes | None:
    try:
        return secrets_store.encrypt_secret(settings, raw_token, aad=_session_aad(token_hash))
    except RuntimeError:
        return None


async def _create_session(
    conn,
    settings: Settings,
    *,
    auth_kind: Literal["github", "operator"],
    github_user_id: int | None,
    github_login: str,
    avatar_url: str | None,
    is_operator: bool,
    installation_ids: list[int],
    github_token: str | None = None,
) -> tuple[str, datetime]:
    raw_token = secrets.token_urlsafe(32)
    digest = _token_hash(raw_token)
    expires_at = datetime.now(UTC) + timedelta(hours=settings.session_ttl_hours)
    enc = _encrypt_optional_token(settings, github_token, digest) if github_token else None
    await conn.execute(
        """
        INSERT INTO portal_sessions
            (token_hash, auth_kind, github_user_id, github_login, avatar_url,
             is_operator, installation_ids, github_token_enc, expires_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (digest, auth_kind, github_user_id, github_login, avatar_url, is_operator,
         installation_ids, enc, expires_at),
    )
    return raw_token, expires_at


async def _resolve_actor(request: Request) -> PortalActor | None:
    settings: Settings = request.app.state.settings
    request_id = request.headers.get("X-Request-Id") or uuid.uuid4().hex

    raw_cookie = request.cookies.get(SESSION_COOKIE)
    if raw_cookie:
        digest = _token_hash(raw_cookie)
        async with request.app.state.pool.connection() as conn:
            cur = await conn.execute(
                """
                SELECT id, auth_kind, github_login, avatar_url, is_operator,
                       installation_ids, expires_at
                FROM portal_sessions WHERE token_hash = %s
                """,
                (digest,),
            )
            row = await cur.fetchone()
        if row is not None and row["expires_at"] > datetime.now(UTC):
            return PortalActor(
                auth_kind=row["auth_kind"],
                login=row["github_login"],
                avatar_url=row["avatar_url"],
                is_operator=bool(row["is_operator"]),
                installation_ids=tuple(row["installation_ids"] or ()),
                session_id=row["id"],
                request_id=request_id,
            )

    header = request.headers.get("Authorization", "")
    expected = settings.admin_token.get_secret_value()
    if expected and header.startswith("Bearer "):
        token = header.removeprefix("Bearer ")
        if hmac.compare_digest(token.encode(), expected.encode()):
            return PortalActor(
                auth_kind="operator",
                login="operator",
                is_operator=True,
                request_id=request_id,
            )
    return None


async def require_portal_actor(request: Request) -> PortalActor:
    actor = await _resolve_actor(request)
    if actor is None:
        raise HTTPException(401, "authentication required")
    return actor


PortalUser = Annotated[PortalActor, Depends(require_portal_actor)]


async def require_installation_access(
    iid: int, request: Request, actor: PortalUser
) -> PortalActor:
    if not actor.is_operator and iid not in actor.installation_ids:
        raise HTTPException(403, "forbidden for this installation")
    async with request.app.state.pool.connection() as conn:
        cur = await conn.execute("SELECT 1 FROM installations WHERE id = %s", (iid,))
        if await cur.fetchone() is None:
            raise HTTPException(404, "installation not found")
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        audit(
            f"portal {request.method} {request.url.path}",
            actor=actor.login,
            installation_id=iid,
            request_id=actor.request_id,
        )
    return actor


ScopedActor = Annotated[PortalActor, Depends(require_installation_access)]


async def _accessible_installations(conn, actor: PortalActor) -> list[dict[str, Any]]:
    if actor.is_operator:
        cur = await conn.execute(
            "SELECT id, account_login, account_type, status, last_webhook_at"
            " FROM installations ORDER BY id"
        )
    elif actor.installation_ids:
        cur = await conn.execute(
            "SELECT id, account_login, account_type, status, last_webhook_at"
            " FROM installations WHERE id = ANY(%s) ORDER BY id",
            (list(actor.installation_ids),),
        )
    else:
        return []
    return await cur.fetchall()


# ---------------------------------------------------------------------------
# Auth routes
# ---------------------------------------------------------------------------

@router.post("/operator")
async def operator_login(request: Request, body: OperatorLoginBody) -> JSONResponse:
    settings: Settings = request.app.state.settings
    expected = settings.admin_token.get_secret_value()
    if not expected:
        raise HTTPException(503, "operator login disabled: HARNESS_ADMIN_TOKEN is not set")
    if not hmac.compare_digest(body.token.encode(), expected.encode()):
        raise HTTPException(401, "invalid operator token")
    async with request.app.state.pool.connection() as conn, conn.transaction():
        raw_token, expires_at = await _create_session(
            conn,
            settings,
            auth_kind="operator",
            github_user_id=None,
            github_login="operator",
            avatar_url=None,
            is_operator=True,
            installation_ids=[],
        )
    resp = JSONResponse({
        "authenticated": True,
        "user": {"login": "operator", "auth_kind": "operator", "is_operator": True,
                 "avatar_url": None, "installation_ids": []},
    })
    resp.set_cookie(
        SESSION_COOKIE,
        raw_token,
        httponly=True,
        samesite="lax",
        secure=_cookie_secure(request),
        expires=expires_at,
        path="/",
    )
    return resp


@router.get("/github/login")
async def github_login(request: Request, next: str = "/") -> RedirectResponse:
    settings: Settings = request.app.state.settings
    if not oauth_enabled(settings):
        raise HTTPException(501, "GitHub OAuth is not configured")
    state = secrets.token_urlsafe(24)
    next_path = _safe_next(next)
    callback_url = f"{settings.portal_url.rstrip('/')}/auth/github/callback"
    params = urlencode({
        "client_id": settings.github_oauth_client_id,
        "redirect_uri": callback_url,
        "state": state,
    })
    url = f"{settings.github_oauth_base_url.rstrip('/')}/login/oauth/authorize?{params}"
    resp = RedirectResponse(url, status_code=302)
    encoded_next = base64.urlsafe_b64encode(next_path.encode("utf-8")).decode("ascii").rstrip("=")
    resp.set_cookie(
        OAUTH_STATE_COOKIE,
        f"{state}.{encoded_next}",
        httponly=True,
        samesite="lax",
        secure=_cookie_secure(request),
        max_age=600,
        path="/",
    )
    return resp


@router.get("/github/callback")
async def github_callback(
    request: Request, code: str = Query(..., min_length=1), state: str = Query(..., min_length=1)
) -> RedirectResponse:
    settings: Settings = request.app.state.settings
    if not oauth_enabled(settings):
        raise HTTPException(501, "GitHub OAuth is not configured")
    cookie_val = request.cookies.get(OAUTH_STATE_COOKIE, "")
    expected_state, _, encoded_next = cookie_val.partition(".")
    if not expected_state or not hmac.compare_digest(state, expected_state):
        raise HTTPException(400, "invalid OAuth state")
    next_path = "/"
    if encoded_next:
        try:
            pad = "=" * (-len(encoded_next) % 4)
            next_path = base64.urlsafe_b64decode(encoded_next + pad).decode("utf-8")
        except Exception:
            next_path = "/"

    client = _oauth_client(request)
    token_url = f"{settings.github_oauth_base_url.rstrip('/')}/login/oauth/access_token"
    token_resp = await client.post(
        token_url,
        headers={"Accept": "application/json"},
        json={
            "client_id": settings.github_oauth_client_id,
            "client_secret": settings.github_oauth_client_secret.get_secret_value(),
            "code": code,
            "redirect_uri": f"{settings.portal_url.rstrip('/')}/auth/github/callback",
        },
    )
    if token_resp.status_code >= 400:
        raise HTTPException(502, "GitHub token exchange failed")
    user_token = token_resp.json().get("access_token")
    if not user_token:
        raise HTTPException(401, "GitHub OAuth did not return an access token")

    user, admin_ids = await fetch_admin_installations(client, settings, user_token)
    async with request.app.state.pool.connection() as conn, conn.transaction():
        raw_token, expires_at = await _create_session(
            conn,
            settings,
            auth_kind="github",
            github_user_id=user.get("id"),
            github_login=user.get("login", "github-user"),
            avatar_url=user.get("avatar_url"),
            is_operator=False,
            installation_ids=admin_ids,
            github_token=user_token,
        )
    dest = f"{settings.portal_url.rstrip('/')}{_safe_next(next_path)}"
    resp = RedirectResponse(dest, status_code=302)
    resp.delete_cookie(OAUTH_STATE_COOKIE, path="/")
    resp.set_cookie(
        SESSION_COOKIE,
        raw_token,
        httponly=True,
        samesite="lax",
        secure=_cookie_secure(request),
        expires=expires_at,
        path="/",
    )
    return resp


@router.get("/github/install-callback")
async def github_install_callback(
    request: Request,
    installation_id: int | None = None,
    setup_action: str | None = None,
) -> RedirectResponse:
    settings: Settings = request.app.state.settings
    actor = await _resolve_actor(request)
    if actor and actor.auth_kind == "github" and actor.session_id:
        await _refresh_session_installations(request, actor)
    params = {}
    if installation_id is not None:
        params["installation_id"] = str(installation_id)
    if setup_action:
        params["setup_action"] = setup_action
    qs = f"?{urlencode(params)}" if params else ""
    dest = f"{settings.portal_url.rstrip('/')}/onboarding{qs}"
    return RedirectResponse(dest, status_code=302)


async def _refresh_session_installations(request: Request, actor: PortalActor) -> list[int]:
    if not actor.session_id or actor.auth_kind != "github":
        return list(actor.installation_ids)
    settings: Settings = request.app.state.settings
    raw_cookie = request.cookies.get(SESSION_COOKIE, "")
    if not raw_cookie:
        return list(actor.installation_ids)
    digest = _token_hash(raw_cookie)
    async with request.app.state.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT github_token_enc FROM portal_sessions WHERE id = %s", (actor.session_id,)
        )
        row = await cur.fetchone()
    if row is None or not row["github_token_enc"]:
        return list(actor.installation_ids)
    try:
        user_token = secrets_store.decrypt_secret(
            settings, bytes(row["github_token_enc"]), aad=_session_aad(digest)
        )
    except Exception:
        return list(actor.installation_ids)
    client = _oauth_client(request)
    _, admin_ids = await fetch_admin_installations(client, settings, user_token)
    async with request.app.state.pool.connection() as conn, conn.transaction():
        await conn.execute(
            "UPDATE portal_sessions SET installation_ids = %s WHERE id = %s",
            (admin_ids, actor.session_id),
        )
    return admin_ids


@router.post("/refresh-installations")
async def refresh_installations(request: Request, actor: PortalUser) -> dict:
    ids = await _refresh_session_installations(request, actor)
    updated = actor.model_copy(update={"installation_ids": tuple(ids)})
    async with request.app.state.pool.connection() as conn:
        installs = await _accessible_installations(conn, updated)
    return {"installation_ids": ids, "installations": installs}


@router.post("/logout")
async def logout(request: Request) -> JSONResponse:
    raw_cookie = request.cookies.get(SESSION_COOKIE)
    if raw_cookie:
        digest = _token_hash(raw_cookie)
        async with request.app.state.pool.connection() as conn, conn.transaction():
            await conn.execute("DELETE FROM portal_sessions WHERE token_hash = %s", (digest,))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(SESSION_COOKIE, path="/")
    return resp


@router.get("/me")
async def me(request: Request) -> dict:
    settings: Settings = request.app.state.settings
    actor = await _resolve_actor(request)
    installs: list[dict[str, Any]] = []
    if actor is not None:
        async with request.app.state.pool.connection() as conn:
            installs = await _accessible_installations(conn, actor)
    return {
        "authenticated": actor is not None,
        "oauth_enabled": oauth_enabled(settings),
        "operator_login_enabled": operator_login_enabled(settings),
        "github_app_slug": settings.github_app_slug,
        "install_url": install_url_for(settings),
        "user": (
            {
                "login": actor.login,
                "auth_kind": actor.auth_kind,
                "is_operator": actor.is_operator,
                "avatar_url": actor.avatar_url,
                "installation_ids": list(actor.installation_ids),
            }
            if actor is not None
            else None
        ),
        "installations": installs,
    }
