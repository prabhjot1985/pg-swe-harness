"""Task triggers from webhooks (task-orchestrator/spec.md §3.2, §3.3, §9, §11).

Runs inside the API's intake transaction, so it only touches Postgres. Everything that
needs GitHub (the trigger's permission check, fetching the issue, comments) happens in
the ``task_start`` job. Events sent by bots, including this harness, never trigger or
cancel anything.
"""

from __future__ import annotations

import logging
import re
from datetime import timedelta
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from harness import tenant_settings
from harness.config import Settings
from harness.github.client import is_bot
from harness.jobs import queue

log = logging.getLogger(__name__)

LIVE = ("queued", "running", "awaiting_review", "iterating")
RESTARTABLE = ("failed", "cancelled", "pr_closed", "budget_exhausted")
WORKING_LABEL = "agent:working"
PR_OPEN_LABEL = "agent:pr-open"
COMMAND = re.compile(r"^\s*/agent\b(?:\s+(fix|stop)\b)?[ \t]*(.*)$", re.IGNORECASE)


def parse_command(body: str | None) -> tuple[str, str] | None:
    """``/agent [text]`` -> ('start', text); ``/agent fix text`` -> ('fix', text);
    ``/agent stop`` -> ('stop', ''). Only the first line counts."""
    first, _, rest = (body or "").partition("\n")
    m = COMMAND.match(first)
    if not m:
        return None
    verb = (m.group(1) or "start").lower()
    text = (m.group(2) + ("\n" + rest if rest else "")).strip()
    return verb, text


def branch_name(number: int | None, title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40].strip("-") or "task"
    return f"agent/{number}-{slug}" if number is not None else f"agent/{slug}"


async def _task_by_key(conn, iid: int, source: str, key: str) -> dict | None:
    cur = await conn.execute(
        "SELECT * FROM tasks WHERE installation_id = %s AND source = %s AND source_key = %s"
        " FOR UPDATE", (iid, source, key))
    return await cur.fetchone()


async def _enqueue_start(conn, settings: Settings, task: dict, *, trigger: str, actor: str,
                         feedback: list[dict] | None = None, human: bool = True,
                         delay_s: int = 0) -> None:
    run_at = None
    if delay_s:
        cur = await conn.execute("SELECT now() + %s AS t", (timedelta(seconds=delay_s),))
        run_at = (await cur.fetchone())["t"]
    await queue.enqueue(conn, installation_id=task["installation_id"], kind="task_start",
                        payload={"task_id": task["id"], "trigger": trigger, "actor": actor,
                                 "human": human, "feedback": feedback or []},
                        run_at=run_at)


async def _notice(conn, settings, task: dict, actor: str, reason: str) -> None:
    """Ask the worker to comment (e.g. 'already working on this') without starting a run."""
    await queue.enqueue(conn, installation_id=task["installation_id"], kind="task_start",
                        payload={"task_id": task["id"], "trigger": "notice", "actor": actor,
                                 "human": True, "feedback": [], "notice": reason})


async def start_or_restart(conn: AsyncConnection, settings: Settings, *, iid: int,
                           repo: dict, source: str, key: str, url: str, number: int | None,
                           title: str, body: str, actor: str, instructions: str = "",
                           project_item: dict | None = None) -> str:
    """A start trigger: create the task, or apply the dedupe rules to an existing one."""
    task = await _task_by_key(conn, iid, source, key)
    if task is None:
        cur = await conn.execute(
            """
            INSERT INTO tasks (installation_id, repo_id, source, source_key, source_url,
                               source_number, requested_by, title, spec, branch,
                               project_item)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *
            """,
            (iid, repo["id"], source, key, url, number, actor, title[:500],
             Jsonb({"title": title, "body_untrusted": body[:20_000],
                    "instructions_untrusted": instructions[:4000]}),
             branch_name(number, title), Jsonb(project_item) if project_item else None))
        task = await cur.fetchone()
        await _enqueue_start(conn, settings, task, trigger="intake", actor=actor)
        return "task:created"
    if task["status"] in LIVE:
        await _notice(conn, settings, task, actor, "live")
        return "task:already_live"
    if task["status"] == "pr_merged":
        await _notice(conn, settings, task, actor, "merged")
        return "task:already_merged"
    # failed / cancelled / pr_closed / budget_exhausted: a new iteration on the same task.
    await conn.execute(
        "UPDATE tasks SET status = 'queued', requested_by = %s, last_error = NULL,"
        " spec = spec || %s, updated_at = now() WHERE id = %s",
        (actor, Jsonb({"instructions_untrusted": instructions[:4000]}), task["id"]))
    trigger = "intake" if task["iterations"] == 0 else "retry"
    await _enqueue_start(conn, settings, task, trigger=trigger, actor=actor,
                         feedback=[{"trigger": "pr_comment", "author": actor,
                                    "text": instructions}] if instructions else [])
    return "task:restarted"


async def request_iteration(conn: AsyncConnection, settings: Settings, task: dict, *,
                            trigger: str, feedback: dict[str, Any], actor: str,
                            human: bool) -> str:
    """An iteration trigger (§9): queue it, or hold it while a run is active."""
    if task["status"] in ("cancelled", "pr_merged", "pr_closed"):
        return f"iteration:ignored_{task['status']}"
    if task["status"] == "budget_exhausted" and not human:
        return "iteration:ignored_budget_exhausted"
    cur = await conn.execute(
        "SELECT 1 FROM task_runs WHERE task_id = %s AND status IN"
        " ('starting', 'running', 'reporting')", (task["id"],))
    if await cur.fetchone() is not None:
        await conn.execute(
            "UPDATE tasks SET pending_feedback = pending_feedback || %s, updated_at = now()"
            " WHERE id = %s", (Jsonb([{**feedback, "human": human, "actor": actor}]),
                               task["id"]))
        return "iteration:pending_feedback"
    if task["status"] == "budget_exhausted":  # a human /agent fix grants one more
        await conn.execute("UPDATE tasks SET extra_iterations = extra_iterations + 1"
                           " WHERE id = %s", (task["id"],))
    await conn.execute("UPDATE tasks SET status = 'iterating', updated_at = now()"
                       " WHERE id = %s", (task["id"],))
    ts = tenant_settings.task_settings(settings, await _overrides(conn, task))
    delay = ts.iteration_debounce_s if trigger in ("review_findings", "ci_failure") else 0
    await _enqueue_start(conn, settings, task, trigger=trigger, actor=actor,
                         feedback=[feedback], human=human, delay_s=delay)
    return "iteration:queued"


async def _overrides(conn, task: dict) -> dict:
    cur = await conn.execute("SELECT settings FROM installations WHERE id = %s",
                             (task["installation_id"],))
    row = await cur.fetchone()
    return (row or {}).get("settings") or {}


async def cancel(conn: AsyncConnection, task: dict, *, reason: str) -> str:
    """Cancel a task (§11): pending starts are dropped, the active run is marked
    ``cancelled`` (the reaper terminates its sandbox) and any draft PR is left alone."""
    if task["status"] in ("cancelled", "pr_merged", "pr_closed"):
        return "cancel:noop"
    await queue.cancel_pending(conn, installation_id=task["installation_id"],
                               serial_key=f"task:{task['id']}", kind="task_start")
    await conn.execute(
        "UPDATE task_runs SET status = 'cancelled', failure_reason = %s"
        " WHERE task_id = %s AND status IN ('starting', 'running', 'reporting')",
        (f"cancelled:{reason}", task["id"]))
    await conn.execute(
        "UPDATE tasks SET status = 'cancelled', last_error = %s, pending_feedback = '[]',"
        " updated_at = now() WHERE id = %s", (f"cancelled:{reason}", task["id"]))
    return "task:cancelled"


async def _repo_row(conn, iid: int, repo: dict) -> dict | None:
    cur = await conn.execute(
        "SELECT id, full_name, is_active FROM repositories WHERE id = %s AND installation_id"
        " = %s", (repo["id"], iid))
    return await cur.fetchone()


def _bot(settings: Settings) -> str | None:
    return f"{settings.github_app_slug}[bot]" if settings.github_app_slug else None


# ---------------------------------------------------------------------------
# Webhook events
# ---------------------------------------------------------------------------

async def apply_issues(conn, settings, overrides, payload, action) -> str:
    iid = payload["installation"]["id"]
    sender, issue, repo = payload.get("sender"), payload["issue"], payload["repository"]
    if is_bot(sender, _bot(settings)):
        return "ignored:issues:bot_sender"
    if issue.get("pull_request"):
        return "ignored:issues:pull_request"
    ts = tenant_settings.task_settings(settings, overrides)
    key = f"{repo['full_name']}#{issue['number']}"
    label = (payload.get("label") or {}).get("name")
    if action in ("unlabeled", "closed"):
        if action == "unlabeled" and label not in (ts.trigger_label, WORKING_LABEL):
            return "ignored:issues:unlabeled"
        task = await _task_by_key(conn, iid, "github_issue", key)
        if task is None:
            return "ignored:issues:no_task"
        return await cancel(conn, task, reason=f"issue_{action}")
    bot = _bot(settings)
    triggered = (action == "labeled" and label == ts.trigger_label) or (
        action == "assigned" and bot is not None
        and (payload.get("assignee") or {}).get("login") == bot)
    if not triggered:
        return f"ignored:issues.{action}"
    if await _repo_row(conn, iid, repo) is None:
        return "ignored:issues:unknown_repo"
    return await start_or_restart(
        conn, settings, iid=iid, repo=repo, source="github_issue", key=key,
        url=issue.get("html_url", ""), number=issue["number"], title=issue.get("title") or "",
        body=issue.get("body") or "", actor=sender["login"])


async def apply_issue_comment(conn, settings, overrides, payload, action) -> str:
    if action != "created":
        return f"ignored:issue_comment.{action}"
    iid = payload["installation"]["id"]
    sender, issue, repo = payload.get("sender"), payload["issue"], payload["repository"]
    if is_bot(sender, _bot(settings)):
        return "ignored:issue_comment:bot_sender"
    cmd = parse_command((payload.get("comment") or {}).get("body"))
    if cmd is None:
        return "ignored:issue_comment:no_command"
    verb, text = cmd
    actor = sender["login"]
    if await _repo_row(conn, iid, repo) is None:
        return "ignored:issue_comment:unknown_repo"
    number = issue["number"]
    on_pr = bool(issue.get("pull_request"))
    agent_task = None
    if on_pr:
        cur = await conn.execute(
            "SELECT * FROM tasks WHERE installation_id = %s AND repo_id = %s AND pr_number = %s"
            " FOR UPDATE", (iid, repo["id"], number))
        agent_task = await cur.fetchone()
    issue_task = None
    if not on_pr:
        issue_task = await _task_by_key(conn, iid, "github_issue",
                                        f"{repo['full_name']}#{number}")
    if verb == "stop":
        task = agent_task or issue_task
        if task is None:
            return "ignored:stop:no_task"
        # Only someone allowed to trigger may stop; checked here against what the API
        # knows: the trigger's requester, or anyone for a task the worker re-checks.
        return await cancel(conn, task, reason=f"stop_command:{actor}")
    if verb == "fix" and agent_task is not None:
        # The permission check runs in task_start, against `actor`.
        return await request_iteration(
            conn, settings, agent_task, trigger="pr_comment", actor=actor, human=True,
            feedback={"trigger": "pr_comment", "author": actor, "text": text[:4000],
                      "pr_number": number})
    if agent_task is not None:
        return "ignored:agent_pr:use_fix"
    source = "pr_comment" if on_pr else "github_issue"
    return await start_or_restart(
        conn, settings, iid=iid, repo=repo, source=source,
        key=f"{repo['full_name']}#{number}", url=issue.get("html_url", ""), number=number,
        title=issue.get("title") or "", body=issue.get("body") or "", actor=actor,
        instructions=text)


async def apply_check_suite(conn, settings, overrides, payload, action) -> str:
    suite = payload.get("check_suite") or {}
    if action != "completed" or suite.get("conclusion") not in ("failure", "timed_out"):
        return f"ignored:check_suite.{action}"
    branch = suite.get("head_branch") or ""
    if not branch.startswith("agent/"):
        return "ignored:check_suite:not_agent_branch"
    iid, repo = payload["installation"]["id"], payload["repository"]
    cur = await conn.execute(
        "SELECT * FROM tasks WHERE installation_id = %s AND repo_id = %s AND branch = %s"
        " FOR UPDATE", (iid, repo["id"], branch))
    task = await cur.fetchone()
    if task is None:
        return "ignored:check_suite:no_task"
    if not tenant_settings.task_settings(settings, overrides).autofix_ci:
        return "ignored:check_suite:autofix_ci_off"
    # Only the agent's own latest push counts (the last succeeded run's head).
    cur = await conn.execute(
        "SELECT result->>'pushed_sha' AS sha FROM task_runs WHERE task_id = %s"
        " AND status = 'succeeded' ORDER BY id DESC LIMIT 1", (task["id"],))
    last = await cur.fetchone()
    if last is None or last["sha"] != suite.get("head_sha"):
        return "ignored:check_suite:not_latest_head"
    return await request_iteration(
        conn, settings, task, trigger="ci_failure", actor="github", human=False,
        feedback={"trigger": "ci_failure", "check_suite_id": suite["id"],
                  "head_sha": suite["head_sha"]})


async def apply_project_item(conn, settings, overrides, payload, action) -> str:
    """Projects v2 (organization projects send webhooks). The item's repository is only
    known after a GraphQL lookup, so the task row is created by ``task_start``."""
    if action != "edited":
        return f"ignored:projects_v2_item.{action}"
    iid = payload["installation"]["id"]
    if is_bot(payload.get("sender"), _bot(settings)):
        return "ignored:projects_v2_item:bot_sender"
    item = payload.get("projects_v2_item") or {}
    change = (payload.get("changes") or {}).get("field_value") or {}
    if change.get("field_name") != "Status":
        return "ignored:projects_v2_item:not_status"
    to = change.get("to") or {}
    to_name = to.get("name") if isinstance(to, dict) else None
    ts = tenant_settings.task_settings(settings, overrides)
    key = item.get("node_id", "")
    task = await _task_by_key(conn, iid, "github_project", key)
    if to_name != ts.project_ready_status:
        if task is not None and task["status"] in LIVE and to_name not in (
                "In Progress", "In Review"):
            return await cancel(conn, task, reason="project_status")
        return "ignored:projects_v2_item:status"
    if item.get("content_type") != "Issue":
        await queue.enqueue(conn, installation_id=iid, kind="task_start", payload={
            "project_item_id": key, "trigger": "notice", "notice": "draft_item",
            "actor": payload["sender"]["login"], "human": True, "feedback": [],
            "project_node": item.get("project_node_id")})
        return "projects_v2_item:draft_rejected"
    if task is not None:
        return await start_or_restart(
            conn, settings, iid=iid, repo={"id": task["repo_id"]}, source="github_project",
            key=key, url=task["source_url"], number=task["source_number"],
            title=task["title"], body="", actor=payload["sender"]["login"])
    await queue.enqueue(conn, installation_id=iid, kind="task_start", payload={
        "project_item_id": key, "project_node": item.get("project_node_id"),
        "content_node": item.get("content_node_id"), "field_node": change.get("field_node_id"),
        "trigger": "intake", "actor": payload["sender"]["login"], "human": True,
        "feedback": []})
    return "projects_v2_item:enqueued"


async def on_pull_request(conn, *, iid: int, repo_id: int, pr: dict, pr_id: int,
                          action: str) -> str | None:
    """Link agent PRs to their task, and finish the task when the PR closes (§9)."""
    branch = (pr.get("head") or {}).get("ref") or ""
    cur = await conn.execute(
        "SELECT * FROM tasks WHERE installation_id = %s AND repo_id = %s AND"
        " (pull_request_id = %s OR pr_number = %s OR branch = %s) FOR UPDATE",
        (iid, repo_id, pr_id, pr["number"], branch))
    task = await cur.fetchone()
    if task is None:
        return None
    await conn.execute(
        "UPDATE tasks SET pull_request_id = %s, pr_number = %s WHERE id = %s",
        (pr_id, pr["number"], task["id"]))
    await conn.execute("UPDATE pull_requests SET is_agent_authored = true WHERE id = %s",
                       (pr_id,))
    if action != "closed":
        return None
    status = "pr_merged" if pr.get("merged") else "pr_closed"
    await queue.cancel_pending(conn, installation_id=iid, serial_key=f"task:{task['id']}",
                               kind="task_start")
    await conn.execute(
        "UPDATE task_runs SET status = 'cancelled', failure_reason = 'pr_closed'"
        " WHERE task_id = %s AND status IN ('starting', 'running', 'reporting')",
        (task["id"],))
    await conn.execute("UPDATE tasks SET status = %s, updated_at = now() WHERE id = %s",
                       (status, task["id"]))
    return f"task:{status}"
