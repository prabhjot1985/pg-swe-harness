"""Publication sinks for the PR Review Agent (review-agent/spec.md §4).

* :class:`GitHubSink` posts one advisory ``COMMENT`` review and persists it,
  fenced on the job's ``lock_token`` and the PR's ``head_sha``.
* :class:`CaptureSink` records shadow reviews (``is_shadow = true``) and never
  calls GitHub or changes PR/job state.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from harness.agents.review.agent import Finding, ReviewResult
from harness.github.client import GitHubClient, GitHubError
from harness.jobs import queue
from harness.jobs.queue import Job, LeaseLost
from harness.llm import Totals

log = logging.getLogger(__name__)


def review_marker(head_sha: str) -> str:
    return f"<!-- pg-swe-harness:review head={head_sha} -->"


def finding_marker(fid: str) -> str:
    return f"<!-- pg-swe-harness:finding_id={fid} -->"


def comment_body(f: Finding) -> str:
    rules = f"\n\n<sub>Team rules: {', '.join(f'#{r}' for r in f.cited_rule_ids)}</sub>" \
        if f.cited_rule_ids else ""
    return (f"**{f.severity.upper()} · {f.category}: {f.title}**\n\n{f.body}{rules}\n\n"
            f"{finding_marker(f.finding_id)}")


def review_body(result: ReviewResult, *, all_in_body: bool = False) -> str:
    parts = [f"**pg-swe-harness review**\n\n{result.summary}".rstrip()]
    body_findings = [f for f in result.findings if all_in_body or not f.posted_inline]
    if body_findings:
        by_file: dict[str, list[Finding]] = defaultdict(list)
        for f in body_findings:
            by_file[f.file].append(f)
        lines = ["", "### Findings not posted inline"]
        for path in sorted(by_file):
            lines.append(f"\n**`{path}`**")
            for f in by_file[path]:
                rules = f" (rules {', '.join(f'#{r}' for r in f.cited_rule_ids)})" \
                    if f.cited_rule_ids else ""
                side = "" if f.side == "RIGHT" else " (removed lines)"
                lines.append(f"- **{f.severity.upper()} · {f.category}** L{f.line_start}"
                             f"-{f.line_end}{side}: {f.title}{rules}\n\n  {f.body}\n"
                             f"  {finding_marker(f.finding_id)}")
        parts.append("\n".join(lines))
    if result.overflow_files:
        parts.append("\n### Not reviewed (over the token budget)\n"
                     + "\n".join(f"- `{p}`" for p in result.overflow_files))
    parts.append(review_marker(result.head_sha))
    return "\n".join(parts)


def inline_comments(result: ReviewResult) -> list[dict[str, Any]]:
    out = []
    for f in result.findings:
        if not f.posted_inline:
            continue
        c: dict[str, Any] = {"path": f.file, "body": comment_body(f), "line": f.line_end,
                             "side": f.side}
        if f.line_start != f.line_end:
            c["start_line"] = f.line_start
            c["start_side"] = f.side
        out.append(c)
    return out


@dataclass
class PublishOutcome:
    review_id: int | None
    github_review_id: int | None
    fenced: bool        # PR and job state were updated
    posted: bool


async def _insert_review(conn, *, installation_id: int, pull_request_id: int,
                         result: ReviewResult, prompt_version: str, model: str,
                         totals: Totals, github_review_id: int | None, is_shadow: bool) -> int:
    if not is_shadow:
        await conn.execute(
            "UPDATE reviews SET superseded = true WHERE pull_request_id = %s AND head_sha = %s"
            " AND is_shadow = false AND superseded = false AND installation_id = %s",
            (pull_request_id, result.head_sha, installation_id))
    cur = await conn.execute(
        """
        INSERT INTO reviews (installation_id, pull_request_id, head_sha, prompt_version, model,
                             findings, cited_rule_ids, github_review_id, is_shadow,
                             token_usage, cost_usd)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id
        """,
        (installation_id, pull_request_id, result.head_sha, prompt_version, model,
         Jsonb([f.record() for f in result.findings]), result.cited_rule_ids,
         github_review_id, is_shadow, Jsonb(totals.as_json()), totals.cost_usd))
    return (await cur.fetchone())["id"]


class _FenceFailed(Exception):
    pass


class GitHubSink:
    def __init__(self, pool: AsyncConnectionPool, gh: GitHubClient, *, job: Job,
                 installation_id: int, pull_request_id: int, repo: str, pr_number: int,
                 post_when_clean: bool):
        self.pool = pool
        self.gh = gh
        self.job = job
        self.installation_id = installation_id
        self.pull_request_id = pull_request_id
        self.repo = repo
        self.pr_number = pr_number
        self.post_when_clean = post_when_clean

    async def _fence_ok(self, head_sha: str) -> bool:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT (SELECT lock_token = %s AND status = 'running' FROM jobs WHERE id = %s)"
                " AS held, (SELECT head_sha = %s AND status <> 'closed' FROM pull_requests"
                " WHERE id = %s AND installation_id = %s) AS current",
                (self.job.lock_token, self.job.id, head_sha, self.pull_request_id,
                 self.installation_id))
            row = await cur.fetchone()
        return bool(row["held"]) and bool(row["current"])

    async def _supersede_earlier(self, head_sha: str) -> None:
        """Minimize bot reviews for this head left by an earlier attempt (§4.1 step 2)."""
        marker = review_marker(head_sha)
        for rv in await self.gh.pr_reviews(self.repo, self.pr_number):
            if marker not in (rv.get("body") or ""):
                continue
            for c in await self.gh.review_comments(self.repo, self.pr_number, rv["id"]):
                try:
                    await self.gh.minimize(c["node_id"])
                except GitHubError:
                    log.warning("could not minimize earlier comment", extra={"review": rv["id"]})
            async with self.pool.connection() as conn, conn.transaction():
                await conn.execute(
                    "UPDATE reviews SET superseded = true WHERE github_review_id = %s"
                    " AND installation_id = %s", (rv["id"], self.installation_id))

    async def _attach_comment_ids(self, result: ReviewResult, github_review_id: int) -> None:
        by_marker = {}
        for c in await self.gh.review_comments(self.repo, self.pr_number, github_review_id):
            for f in result.findings:
                if finding_marker(f.finding_id) in (c.get("body") or ""):
                    by_marker[f.finding_id] = c["id"]
        for f in result.findings:
            f.github_comment_id = by_marker.get(f.finding_id)

    async def publish(self, result: ReviewResult, *, prompt_version: str, model: str,
                      totals: Totals) -> PublishOutcome:
        head = result.head_sha
        if not await self._fence_ok(head):
            log.info("review not published: fence failed before posting",
                     extra={"job_id": self.job.id})
            return PublishOutcome(None, None, fenced=False, posted=False)

        github_review_id = None
        posted = False
        if result.findings or self.post_when_clean:
            await self._supersede_earlier(head)
            try:
                resp = await self.gh.post_review(self.repo, self.pr_number, commit_id=head,
                                                 body=review_body(result),
                                                 comments=inline_comments(result))
            except GitHubError as exc:
                if exc.status != 422:
                    raise
                # An anchor GitHub still rejects: retry once with everything in the body.
                for f in result.findings:
                    f.posted_inline = False
                resp = await self.gh.post_review(self.repo, self.pr_number, commit_id=head,
                                                 body=review_body(result, all_in_body=True),
                                                 comments=[])
            github_review_id = resp["id"]
            posted = True
            if any(f.posted_inline for f in result.findings):
                await self._attach_comment_ids(result, github_review_id)

        return await self._persist(result, prompt_version=prompt_version, model=model,
                                   totals=totals, github_review_id=github_review_id,
                                   posted=posted)

    async def _persist(self, result: ReviewResult, *, prompt_version: str, model: str,
                       totals: Totals, github_review_id: int | None, posted: bool
                       ) -> PublishOutcome:
        review_id = None
        fenced = True
        async with self.pool.connection() as conn, conn.transaction():
            if not result.skipped:  # clean reviews are recorded too (cost attribution)
                review_id = await _insert_review(
                    conn, installation_id=self.installation_id,
                    pull_request_id=self.pull_request_id, result=result,
                    prompt_version=prompt_version, model=model, totals=totals,
                    github_review_id=github_review_id, is_shadow=False)
            try:
                async with conn.transaction():  # savepoint: the fenced part
                    cur = await conn.execute(
                        "UPDATE pull_requests SET status = 'completed', last_reviewed_sha = %s,"
                        " error = NULL, updated_at = now()"
                        " WHERE id = %s AND head_sha = %s AND installation_id = %s",
                        (result.head_sha, self.pull_request_id, result.head_sha,
                         self.installation_id))
                    if cur.rowcount == 0:
                        raise _FenceFailed
                    await queue.complete(conn, self.job)
            except (_FenceFailed, LeaseLost):
                # Keep the reviews row so feedback on posted comments is attributable;
                # the next review of this head finds the GitHub review by its marker.
                fenced = False
        return PublishOutcome(review_id, github_review_id, fenced=fenced, posted=posted)


class CaptureSink:
    """Shadow reviews: a ``reviews`` row with ``is_shadow = true``, nothing else."""

    def __init__(self, pool: AsyncConnectionPool | None, *, installation_id: int | None = None,
                 pull_request_id: int | None = None):
        self.pool = pool
        self.installation_id = installation_id
        self.pull_request_id = pull_request_id
        self.captured: list[ReviewResult] = []

    async def publish(self, result: ReviewResult, *, prompt_version: str, model: str,
                      totals: Totals) -> PublishOutcome:
        self.captured.append(result)
        review_id = None
        if self.pool is not None and self.pull_request_id is not None and not result.skipped:
            async with self.pool.connection() as conn, conn.transaction():
                review_id = await _insert_review(
                    conn, installation_id=self.installation_id,
                    pull_request_id=self.pull_request_id, result=result,
                    prompt_version=prompt_version, model=model, totals=totals,
                    github_review_id=None, is_shadow=True)
        return PublishOutcome(review_id, None, fenced=False, posted=False)
