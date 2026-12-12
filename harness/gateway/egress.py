"""Egress allowlist proxy (task-orchestrator/spec.md §5.2).

Sandboxes reach the internet only through this proxy (``HTTPS_PROXY``). It authenticates
the run with ``Proxy-Authorization: Basic run:<run token>``, looks up the run's tenant,
and allows a connection only to hosts on that tenant's ``task.egress_allowlist``
(defaults plus tenant additions), on ports 443 and 80. ``CONNECT`` tunnels and plain
HTTP requests are both supported; nothing is decrypted.

The sandbox network must not route anywhere else: in docker-compose the sandbox network
is ``internal`` and only this proxy, the gateway and the API join it.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import time
from datetime import UTC, datetime

from harness import tenant_settings
from harness.config import Settings

log = logging.getLogger(__name__)

ALLOWED_PORTS = {443, 80}
CACHE_S = 60
MAX_HEADER = 64 * 1024


def host_allowed(host: str, allowlist: tuple[str, ...] | list[str]) -> bool:
    host = host.lower().rstrip(".")
    for entry in allowlist:
        entry = entry.lower().rstrip(".")
        if entry.startswith("*."):
            if host.endswith(entry[1:]) and host != entry[2:]:
                return True
        elif host == entry:
            return True
    return False


class RunResolver:
    """Run token -> allowlist, from Postgres, cached briefly."""

    def __init__(self, pool, settings: Settings):
        self.pool, self.settings = pool, settings
        self._cache: dict[str, tuple[float, tuple[str, ...] | None]] = {}

    async def allowlist(self, token: str) -> tuple[str, ...] | None:
        digest = hashlib.sha256(token.encode()).hexdigest()
        hit = self._cache.get(digest)
        if hit and time.monotonic() - hit[0] < CACHE_S:
            return hit[1]
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT r.status, r.deadline_at, i.settings FROM task_runs r"
                " JOIN installations i ON i.id = r.installation_id"
                " WHERE r.run_token_hash = %s", (digest,))
            row = await cur.fetchone()
        value = None
        if row and row["status"] in ("starting", "running") and \
                datetime.now(UTC) < row["deadline_at"]:
            value = tenant_settings.task_settings(self.settings, row["settings"]).egress_allowlist
        self._cache[digest] = (time.monotonic(), value)
        return value


def _proxy_token(headers: dict[str, str]) -> str:
    auth = headers.get("proxy-authorization", "")
    if not auth.lower().startswith("basic "):
        return ""
    try:
        user, _, password = base64.b64decode(auth[6:]).decode().partition(":")
    except ValueError:
        return ""
    return password if user == "run" else ""


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, asyncio.CancelledError):
        pass
    finally:
        try:
            writer.close()
        except Exception:
            pass


class EgressProxy:
    def __init__(self, resolver, *, internal_endpoints: set[tuple[str, int]] | None = None):
        self.resolver = resolver
        self.internal_endpoints = internal_endpoints or set()

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
            writer.close()
            return
        lines = head.decode("latin-1").split("\r\n")
        try:
            method, target, version = lines[0].split(" ", 2)
        except ValueError:
            return await self._reply(writer, 400, "bad request")
        headers = {k.strip().lower(): v.strip()
                   for k, _, v in (ln.partition(":") for ln in lines[1:] if ln)}
        allowlist = await self.resolver.allowlist(_proxy_token(headers))
        if allowlist is None:
            return await self._reply(writer, 407, "proxy authentication required")

        if method.upper() == "CONNECT":
            host, _, port_s = target.rpartition(":")
            port = int(port_s) if port_s.isdigit() else 443
        else:
            if not target.startswith("http://"):
                return await self._reply(writer, 400, "absolute http:// URL required")
            rest = target[7:]
            hostport, _, path = rest.partition("/")
            host, _, port_s = hostport.partition(":")
            port = int(port_s) if port_s.isdigit() else 80
        host = host.strip("[]")
        is_internal = (host.lower(), port) in self.internal_endpoints
        if not is_internal and (port not in ALLOWED_PORTS or not host_allowed(host, allowlist)):
            log.info("egress denied", extra={"host": host, "port": port})
            return await self._reply(writer, 403, f"egress to {host}:{port} is not allowed")
        try:
            up_reader, up_writer = await asyncio.wait_for(
                asyncio.open_connection(host, port), 15)
        except (OSError, TimeoutError):
            return await self._reply(writer, 502, "upstream connection failed")

        if method.upper() == "CONNECT":
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()
        else:
            kept = [ln for ln in lines[1:] if ln and not ln.lower().startswith(
                ("proxy-authorization:", "proxy-connection:"))]
            request = f"{method} /{path} {version}\r\n" + "\r\n".join(kept) + "\r\n\r\n"
            up_writer.write(request.encode("latin-1"))
            await up_writer.drain()
        await asyncio.gather(_pipe(reader, up_writer), _pipe(up_reader, writer))

    async def _reply(self, writer: asyncio.StreamWriter, status: int, text: str) -> None:
        reason = {400: "Bad Request", 403: "Forbidden", 407: "Proxy Authentication Required",
                  502: "Bad Gateway"}[status]
        extra = 'Proxy-Authenticate: Basic realm="harness"\r\n' if status == 407 else ""
        body = text.encode()
        writer.write(f"HTTP/1.1 {status} {reason}\r\n{extra}Content-Length: {len(body)}\r\n"
                     f"Connection: close\r\n\r\n".encode() + body)
        try:
            await writer.drain()
        finally:
            writer.close()


async def serve(settings: Settings, host: str = "0.0.0.0", port: int = 3128) -> None:
    from urllib.parse import urlparse

    from harness.db.pool import api_pool

    internal_endpoints: set[tuple[str, int]] = set()
    if settings.sandbox_gateway_url:
        parsed = urlparse(settings.sandbox_gateway_url)
        if parsed.hostname:
            default_port = 443 if parsed.scheme == "https" else 80
            internal_endpoints.add((parsed.hostname.lower(), parsed.port or default_port))

    pool = api_pool(settings)
    await pool.open()
    proxy = EgressProxy(RunResolver(pool, settings), internal_endpoints=internal_endpoints)
    server = await asyncio.start_server(proxy.handle, host, port, limit=MAX_HEADER)
    log.info("egress proxy listening", extra={"port": port})
    try:
        async with server:
            await server.serve_forever()
    finally:
        await pool.close()
