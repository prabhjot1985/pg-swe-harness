"""GitHub App authentication and rate-limit handling (spec.md §5.4, §7).

Installation tokens are minted in memory, cached per installation, refreshed
five minutes before expiry, and never written to Postgres or logs.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
import jwt

REFRESH_MARGIN = timedelta(minutes=5)


class RateLimited(Exception):  # noqa: N818 - domain name, not an error class
    """GitHub asked us to back off until ``reset_at`` (spec.md §5.4)."""

    def __init__(self, reset_at: datetime):
        super().__init__(f"GitHub rate limit until {reset_at.isoformat()}")
        self.reset_at = reset_at


def raise_for_rate_limit(resp: httpx.Response, *, now: datetime | None = None) -> None:
    """Raise :class:`RateLimited` for a 403/429 rate-limit response."""
    if resp.status_code not in (403, 429):
        return
    now = now or datetime.now(UTC)
    retry_after = resp.headers.get("Retry-After")
    if retry_after is not None:
        raise RateLimited(now + timedelta(seconds=int(retry_after)))
    if resp.headers.get("X-RateLimit-Remaining") == "0":
        reset = resp.headers.get("X-RateLimit-Reset")
        if reset is not None:
            raise RateLimited(datetime.fromtimestamp(int(reset), UTC))
        raise RateLimited(now + timedelta(seconds=60))
    if resp.status_code == 429:
        raise RateLimited(now + timedelta(seconds=60))


@dataclass
class _Token:
    value: str
    expires_at: datetime


class GitHubApp:
    def __init__(self, app_id: str, private_key: str, *, client: httpx.AsyncClient | None = None):
        self._app_id = app_id
        self._private_key = private_key
        self._client = client or httpx.AsyncClient(timeout=10)
        self._tokens: dict[int, _Token] = {}
        self._locks: dict[int, asyncio.Lock] = {}

    def app_jwt(self, *, now: float | None = None) -> str:
        now = int(now if now is not None else time.time())
        # Backdate iat for clock drift; GitHub caps exp at 10 minutes.
        payload = {"iat": now - 60, "exp": now + 540, "iss": self._app_id}
        return jwt.encode(payload, self._private_key, algorithm="RS256")

    async def installation_token(self, installation_id: int, api_url: str) -> str:
        lock = self._locks.setdefault(installation_id, asyncio.Lock())
        async with lock:
            cached = self._tokens.get(installation_id)
            if cached and cached.expires_at - REFRESH_MARGIN > datetime.now(UTC):
                return cached.value
            resp = await self._client.post(
                f"{api_url.rstrip('/')}/app/installations/{installation_id}/access_tokens",
                headers={
                    "Authorization": f"Bearer {self.app_jwt()}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
            )
            raise_for_rate_limit(resp)
            resp.raise_for_status()
            body = resp.json()
            token = _Token(
                value=body["token"],
                expires_at=datetime.fromisoformat(body["expires_at"].replace("Z", "+00:00")),
            )
            self._tokens[installation_id] = token
            return token.value

    async def scoped_token(self, installation_id: int, api_url: str, *, repository: str,
                           permissions: dict[str, str]) -> tuple[str, datetime]:
        """A fresh token restricted to one repository and the given permissions.

        Never cached: sandboxes get read-only ones (task-orchestrator/spec.md §5.3) and the
        worker mints a write one at publish time.
        """
        resp = await self._client.post(
            f"{api_url.rstrip('/')}/app/installations/{installation_id}/access_tokens",
            headers={
                "Authorization": f"Bearer {self.app_jwt()}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            json={"repositories": [repository.split("/", 1)[-1]], "permissions": permissions},
        )
        raise_for_rate_limit(resp)
        resp.raise_for_status()
        body = resp.json()
        return body["token"], datetime.fromisoformat(body["expires_at"].replace("Z", "+00:00"))

    def forget(self, installation_id: int) -> None:
        """Drop a cached token (on uninstall or a 401)."""
        self._tokens.pop(installation_id, None)

    async def aclose(self) -> None:
        await self._client.aclose()
