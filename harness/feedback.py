"""Online feedback on posted findings (review-agent/spec.md §5).

Webhook signals (``fixed``, ``dismissed``, ``deleted``) are recorded by the API
inside its intake transaction; reactions (``thumbs_up``/``thumbs_down``) by a
worker poller, since GitHub sends no webhook for them. Feedback never triggers a
review, and signals from bots (including this harness) are ignored.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from harness.config import Settings
from harness.github.app import RateLimited
from harness.github.client import GitHubError, is_bot

log = logging.getLogger(__name__)

_FINDING_MARKER = re.compile(r"<!-- pg-swe-harness:finding_id=([0-9a-f]{16}(?:-\d+)?) -->")


async def _locate(conn: AsyncConnection, installation_id: int, comment_id: int,
                  body: str | None) -> tuple[int, str] | None:
    """Map a GitHub comment to ``(review_id, finding_id)``: by stored comment id first,
    then by the finding marker in the comment body."""
    cur = await conn.execute(
        "SELECT r.id, f->>'finding_id' AS finding_id"
        " FROM reviews r, jsonb_array_elements(r.findings) f"
        " WHERE r.installation_id = %s AND r.findings @> %s"
        " AND (f->>'github_comment_id')::bigint = %s ORDER BY r.id DESC LIMIT 1",
        (installation_id, Jsonb([{"github_comment_id": comment_id}]), comment_id))
    row = await cur.fetchone()
    if row:
        return row["id"], row["finding_id"]
    m = _FINDING_MARKER.search(body or "")
    if not m:
        return None
    cur = await conn.execute(
        "SELECT id FROM reviews WHERE installation_id = %s AND is_shadow = false"
        " AND findings @> %s ORDER BY id DESC LIMIT 1",
        (installation_id, Jsonb([{"finding_id": m.group(1)}])))
    row = await cur.fetchone()
    return (row["id"], m.group(1)) if row else None


async def record(conn: AsyncConnection, *, installation_id: int, review_id: int,
                 finding_id: str, signal: str, comment_id: int | None,
                 actor: str | None) -> bool:
    cur = await conn.execute(
        "INSERT INTO finding_feedback (installation_id, review_id, finding_id,"
        " github_comment_id, signal, actor_login) VALUES (%s, %s, %s, %s, %s, %s)"
        " ON CONFLICT (review_id, finding_id, signal) DO NOTHING RETURNING 1",
        (installation_id, review_id, finding_id, comment_id, signal, actor))
    return await cur.fetchone() is not None


async def apply_webhook(conn: AsyncConnection, settings: Settings, *, event: str,
                        payload: dict[str, Any]) -> str:
    """Record feedback from ``pull_request_review_thread`` / ``pull_request_review_comment``."""
    iid = payload["installation"]["id"]
    bot = f"{settings.github_app_slug}[bot]" if settings.github_app_slug else None
    sender = payload.get("sender")
    if is_bot(sender, bot):
        return f"ignored:{event}:bot_sender"
    action = payload.get("action")

    if event == "pull_request_review_thread" and action == "resolved":
        comments = (payload.get("thread") or {}).get("comments") or []
        if not comments:
            return "ignored:thread_empty"
        root = comments[0]
        located = await _locate(conn, iid, root["id"], root.get("body"))
        if located is None:
            return "ignored:not_ours"
        # GitHub reports position = null once the anchored lines changed (outdated).
        signal = "fixed" if root.get("position") is None else "dismissed"
        await record(conn, installation_id=iid, review_id=located[0], finding_id=located[1],
                     signal=signal, comment_id=root["id"], actor=sender.get("login"))
        return f"feedback:{signal}"

    if event == "pull_request_review_comment" and action == "deleted":
        comment = payload.get("comment") or {}
        located = await _locate(conn, iid, comment.get("id", 0), comment.get("body"))
        if located is None:
            return "ignored:not_ours"
        await record(conn, installation_id=iid, review_id=located[0], finding_id=located[1],
                     signal="deleted", comment_id=comment.get("id"), actor=sender.get("login"))
        return "feedback:deleted"
    return f"ignored:{event}.{action}"


class ReactionsPoller:
    """Every 15 minutes, read reactions on bot comments from PRs that are open or were
    closed within ``feedback.poll_window_days``, with conditional requests."""

    def __init__(self, pool: AsyncConnectionPool, settings: Settings, services):
        self.pool = pool
        self.settings = settings
        self.services = services
        self._etags: dict[int, str] = {}

    async def run(self) -> int:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                """
                SELECT rv.id AS review_id, rv.installation_id, rv.findings, r.full_name,
                       i.github_api_url
                FROM reviews rv
                JOIN pull_requests p ON p.id = rv.pull_request_id
                JOIN repositories r ON r.id = p.repo_id
                JOIN installations i ON i.id = rv.installation_id
                WHERE rv.is_shadow = false AND rv.github_review_id IS NOT NULL
                  AND i.status = 'active'
                  AND (i.rate_limit_reset_at IS NULL OR i.rate_limit_reset_at <= now())
                  AND (p.status <> 'closed'
                       OR p.updated_at > now() - make_interval(days => %s))
                ORDER BY rv.installation_id, rv.id
                """, (self.settings.feedback_poll_window_days,))
            reviews = await cur.fetchall()

        recorded = 0
        paused: set[int] = set()
        for rv in reviews:
            iid = rv["installation_id"]
            if iid in paused:
                continue
            gh = self.services.github_for(iid, rv["github_api_url"])
            for f in rv["findings"] or []:
                cid = f.get("github_comment_id")
                if not cid:
                    continue
                try:
                    reactions, etag = await gh.comment_reactions(rv["full_name"], cid,
                                                                 self._etags.get(cid))
                except RateLimited as rl:
                    await self._cooldown(iid, rl.reset_at)
                    paused.add(iid)
                    break
                except GitHubError:
                    continue
                if etag:
                    self._etags[cid] = etag
                if reactions is None:
                    continue
                humans = [r for r in reactions if not is_bot(r.get("user"),
                                                              self.services.bot_login)]
                for content, signal in (("+1", "thumbs_up"), ("-1", "thumbs_down")):
                    voters = [r["user"]["login"] for r in humans if r.get("content") == content]
                    if not voters:
                        continue
                    async with self.pool.connection() as conn, conn.transaction():
                        if await record(conn, installation_id=iid, review_id=rv["review_id"],
                                        finding_id=f["finding_id"], signal=signal,
                                        comment_id=cid, actor=voters[0]):
                            recorded += 1
        if recorded:
            log.info("reactions recorded", extra={"count": recorded})
        return recorded

    async def _cooldown(self, installation_id: int, reset_at: datetime) -> None:
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute(
                "UPDATE installations SET rate_limit_reset_at ="
                " GREATEST(COALESCE(rate_limit_reset_at, %s), %s) WHERE id = %s",
                (reset_at, reset_at, installation_id))
        log.warning("reactions poller rate limited",
                    extra={"installation_id": installation_id,
                           "reset_in_s": int((reset_at - datetime.now(UTC)).total_seconds())})
