"""Scratch git workspace for the Code Agent (code-agent/spec.md §3.1).

The workspace is a **bare** partial clone (``--filter=blob:none``) in a fresh
temporary directory. Nothing is ever checked out: file contents are read from
git objects (``git cat-file``), so a symlink in the repository cannot point a
read outside the workspace, and no repository code, hook, filter or textconv
driver can run. The token travels in an ``http.extraHeader`` set through the
environment, never on the command line or in the remote URL.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import os
import shutil
import tempfile
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)

GIT_TIMEOUT_S = 120


class GitError(Exception):
    pass


class RepoTooLarge(Exception):  # noqa: N818
    """The fetch exceeded the per-job disk quota (``error = 'repo_too_large'``)."""


def _dir_size(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return total


class Workspace:
    def __init__(self, path: Path, env: dict[str, str], quota_bytes: int):
        self.path = path
        self._env = env
        self._quota = quota_bytes

    @classmethod
    async def open(cls, *, remote_url: str, token: str | None, quota_bytes: int,
                   allow_local: bool = False) -> Workspace:
        """``allow_local`` permits file:// remotes; tests and offline evals only."""
        path = Path(tempfile.mkdtemp(prefix="harness-ws-"))
        config = {
            "core.hooksPath": "/dev/null",
            "protocol.file.allow": "always" if allow_local else "never",
            "protocol.ext.allow": "never",
            "core.quotePath": "false",
            "core.symlinks": "false",
            "credential.helper": "",
            "diff.external": "",
            "advice.detachedHead": "false",
            "fetch.recurseSubmodules": "false",
        }
        if token:
            basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
            config["http.extraHeader"] = f"Authorization: Basic {basic}"
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(path),
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_ALLOW_PROTOCOL": "https:http:file" if allow_local else "https:http",
            "GIT_CONFIG_COUNT": str(len(config)),
        }
        for i, (k, v) in enumerate(config.items()):
            env[f"GIT_CONFIG_KEY_{i}"] = k
            env[f"GIT_CONFIG_VALUE_{i}"] = v
        ws = cls(path, env, quota_bytes)
        try:
            await ws.git("init", "--bare", "--quiet", ".")
            await ws.git("remote", "add", "origin", remote_url)
            await ws.git("config", "remote.origin.promisor", "true")
            await ws.git("config", "remote.origin.partialclonefilter", "blob:none")
        except BaseException:
            ws.close()
            raise
        return ws

    def close(self) -> None:
        shutil.rmtree(self.path, ignore_errors=True)

    async def __aenter__(self) -> Workspace:
        return self

    async def __aexit__(self, *exc) -> None:
        self.close()

    async def git(self, *args: str, timeout: float = GIT_TIMEOUT_S,  # noqa: ASYNC109
                  check: bool = True, extra_env: dict[str, str] | None = None) -> bytes:
        proc = await asyncio.create_subprocess_exec(
            "git", *args, cwd=self.path, env={**self._env, **(extra_env or {})},
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            raise GitError(f"git {args[0]} timed out") from None
        if check and proc.returncode != 0:
            # stderr may echo the remote URL but never the token (it is a header).
            raise GitError(f"git {args[0]} failed: {err.decode(errors='replace')[:300]}")
        return out

    def check_quota(self) -> None:
        if _dir_size(self.path) > self._quota:
            raise RepoTooLarge(self.path.name)

    async def fetch(self, *refs: str) -> None:
        await self.git("fetch", "--quiet", "--no-tags", "--filter=blob:none", "origin", *refs)
        self.check_quota()

    async def has_commit(self, sha: str) -> bool:
        out = await self.git("cat-file", "-t", sha, check=False)
        return out.strip() == b"commit"

    async def fetch_commits(self, shas: list[str], fallback_refs: list[str]) -> None:
        """Fetch commits by SHA; on failure, fetch ``fallback_refs`` (e.g. refs/pull/N/head)."""
        try:
            await self.fetch(*shas)
        except GitError:
            await self.fetch(*fallback_refs)
        missing = [s for s in shas if not await self.has_commit(s)]
        if missing:
            await self.fetch(*fallback_refs, *missing)

    async def merge_base(self, a: str, b: str) -> str:
        return (await self.git("merge-base", a, b)).decode().strip()

    async def diff(self, base: str, head: str) -> str:
        out = await self.git("diff", "--no-ext-diff", "--no-textconv", "--no-color",
                             "--unified=3", "-M", "--src-prefix=a/", "--dst-prefix=b/",
                             base, head)
        self.check_quota()
        return out.decode("utf-8", "replace")

    async def read(self, sha: str, path: str, max_bytes: int | None = None) -> bytes | None:
        """Blob content of ``path`` at ``sha`` from the object store; ``None`` if absent."""
        spec = f"{sha}:{path}"
        kind = (await self.git("cat-file", "-t", spec, check=False)).strip()
        if kind != b"blob":
            return None
        size = int((await self.git("cat-file", "-s", spec)).strip() or 0)
        if max_bytes is not None and size > max_bytes:
            data = await self.git("cat-file", "blob", spec)
            return data[:max_bytes]
        return await self.git("cat-file", "blob", spec)

    async def rev_parse(self, ref: str) -> str:
        return (await self.git("rev-parse", ref)).decode().strip()

    async def commit_time(self, sha: str) -> datetime:
        out = (await self.git("show", "-s", "--format=%cI", sha)).decode().strip()
        return datetime.fromisoformat(out)

    async def tracked_files(self, sha: str) -> list[str]:
        out = await self.git("-c", "core.quotePath=false", "ls-tree", "-r", "-z",
                             "--name-only", sha)
        return [p for p in out.decode("utf-8", "replace").split("\0") if p]

    async def latest_change_times(self, sha: str, max_commits: int = 20_000
                                  ) -> dict[str, int]:
        """Path -> unix time of its most recent commit (newest-first ordering, §5.2)."""
        out = await self.git("log", f"--max-count={max_commits}", "--format=%x00%ct",
                             "--name-only", "--no-renames", sha, timeout=300)
        times: dict[str, int] = {}
        current = 0
        for line in out.decode("utf-8", "replace").split("\n"):
            if line.startswith("\0"):
                current = int(line[1:] or 0)
            elif line and line not in times:
                times[line] = current
        return times
