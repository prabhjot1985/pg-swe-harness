"""Apply verified, deduplicated webhook events (spec.md §4.1 steps 3-4, §4.2, §4.3).

Runs inside the API's single short transaction. Never calls GitHub or an LLM.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from psycopg import AsyncConnection

from harness import feedback, tenant_settings
from harness.config import Settings
from harness.jobs import queue
from harness.log import audit
from harness.tasks import intake as task_intake

log = logging.getLogger(__name__)

DEFAULT_API_URL = "https://api.github.com"
PR_OPEN_ACTIONS = {"opened", "reopened", "synchronize", "ready_for_review", "edited"}


def api_url_from(installation: dict[str, Any]) -> str:
    """Derive the REST base URL (GitHub Enterprise Server aware) from the payload."""
    url = installation.get("access_tokens_url") or ""
    m = re.match(r"^(https?://.+?)/app/installations/\d+/access_tokens$", url)
    return m.group(1) if m else DEFAULT_API_URL


async def apply_event(conn: AsyncConnection, settings: Settings, *, event: str,
                      payload: dict[str, Any], delivery_id: str) -> str:
    """Apply one event. Returns a short outcome label for logs and tests."""
    action = payload.get("action", "")
    installation_id = (payload.get("installation") or {}).get("id")
    if installation_id is None:
        return "ignored:no_installation"

    cur = await conn.execute(
        "SELECT status, settings FROM installations WHERE id = %s FOR UPDATE",
        (installation_id,),
    )
    inst = await cur.fetchone()

    is_lifecycle = event == "installation"
    if inst is None and not (is_lifecycle and action in ("created", "unsuspend")):
        return "ignored:unknown_installation"
    if inst is not None and inst["status"] == "suspended" and not is_lifecycle:
        return "ignored:suspended"
    if inst is not None:
        await conn.execute(
            "UPDATE installations SET last_webhook_at = now() WHERE id = %s", (installation_id,)
        )

    ctx = {"installation_id": installation_id, "delivery_id": delivery_id}
    match event:
        case "installation":
            return await _installation(conn, settings, payload, action, ctx)
        case "installation_repositories":
            return await _installation_repositories(conn, settings, payload, action, ctx)
        case "repository":
            return await _repository(conn, payload, action, ctx)
        case "pull_request":
            overrides = inst["settings"] if inst else {}
            return await _pull_request(conn, settings, overrides, payload, action, ctx)
        case "issues" | "issue_comment" | "check_suite" | "projects_v2_item":
            handler = {"issues": task_intake.apply_issues,
                       "issue_comment": task_intake.apply_issue_comment,
                       "check_suite": task_intake.apply_check_suite,
                       "projects_v2_item": task_intake.apply_project_item}[event]
            return await handler(conn, settings, inst["settings"] if inst else {}, payload,
                                 action)
        case "pull_request_review_thread" | "pull_request_review_comment":
            # Feedback only: recorded for the Review and Wiki agents, never enqueues a
            # review (§4.3).
            return await feedback.apply_webhook(conn, settings, event=event, payload=payload)
        case _:
            return f"ignored:{event}"


# ---------------------------------------------------------------------------
# Tenant and repository lifecycle (§4.2)
# ---------------------------------------------------------------------------

async def _upsert_repo(conn: AsyncConnection, settings: Settings, installation_id: int,
                       repo: dict[str, Any]) -> bool:
    """Upsert a repository row; return whether it is active."""
    is_active = not repo.get("archived", False)
    await conn.execute(
        """
        INSERT INTO repositories (id, installation_id, full_name, default_branch,
                                  is_active, embedding_model)
        VALUES (%s, %s, %s, %s, %s, %s)
        ON CONFLICT (id) DO UPDATE SET
            installation_id = EXCLUDED.installation_id,
            full_name = EXCLUDED.full_name,
            default_branch = CASE WHEN %s THEN EXCLUDED.default_branch
                                  ELSE repositories.default_branch END,
            is_active = CASE WHEN %s THEN EXCLUDED.is_active ELSE repositories.is_active END,
            updated_at = now()
        """,
        (repo["id"], installation_id, repo["full_name"], repo.get("default_branch") or "main",
         is_active, settings.embedding_model,
         # Installation payloads omit default_branch/archived: keep what we know.
         "default_branch" in repo, "archived" in repo),
    )
    return is_active


async def _installation(conn, settings, payload, action, ctx) -> str:
    inst = payload["installation"]
    iid = inst["id"]
    if action in ("created", "unsuspend"):
        account = inst.get("account") or {}
        await conn.execute(
            """
            INSERT INTO installations (id, account_login, account_type, github_api_url,
                                       status, last_webhook_at)
            VALUES (%s, %s, %s, %s, 'active', now())
            ON CONFLICT (id) DO UPDATE SET
                account_login = EXCLUDED.account_login,
                account_type = EXCLUDED.account_type,
                github_api_url = EXCLUDED.github_api_url,
                status = 'active',
                last_webhook_at = now(),
                updated_at = now()
            """,
            (iid, account.get("login", ""), account.get("type", "Organization"),
             api_url_from(inst)),
        )
        for repo in payload.get("repositories") or []:
            if await _upsert_repo(conn, settings, iid, repo):
                await queue.enqueue(conn, installation_id=iid, kind="repo_backfill",
                                    payload={"repo_id": repo["id"]})
        audit(f"installation.{action}", actor="github", **ctx)
        return f"installation:{action}"
    if action == "suspend":
        await conn.execute(
            "UPDATE installations SET status = 'suspended', updated_at = now() WHERE id = %s",
            (iid,),
        )
        audit("installation.suspend", actor="github", **ctx)
        return "installation:suspend"
    if action == "deleted":
        await conn.execute("DELETE FROM installations WHERE id = %s", (iid,))
        audit("installation.deleted", actor="github", **ctx)
        return "installation:deleted"
    return f"ignored:installation.{action}"


async def _installation_repositories(conn, settings, payload, action, ctx) -> str:
    iid = ctx["installation_id"]
    if action == "added":
        for repo in payload.get("repositories_added") or []:
            if await _upsert_repo(conn, settings, iid, repo):
                await queue.enqueue(conn, installation_id=iid, kind="repo_backfill",
                                    payload={"repo_id": repo["id"]})
    elif action == "removed":
        for repo in payload.get("repositories_removed") or []:
            await queue.cancel_pending(conn, installation_id=iid, repo_id=repo["id"])
            await conn.execute(
                "DELETE FROM repositories WHERE id = %s AND installation_id = %s",
                (repo["id"], iid),
            )
    else:
        return f"ignored:installation_repositories.{action}"
    audit(f"installation_repositories.{action}", actor="github", **ctx)
    return f"installation_repositories:{action}"


async def _repository(conn, payload, action, ctx) -> str:
    iid = ctx["installation_id"]
    repo = payload["repository"]
    params = (repo["id"], iid)
    if action in ("renamed", "transferred"):
        await conn.execute(
            "UPDATE repositories SET full_name = %s, updated_at = now()"
            " WHERE id = %s AND installation_id = %s",
            (repo["full_name"], *params),
        )
    elif action == "edited" and "default_branch" in (payload.get("changes") or {}):
        cur = await conn.execute(
            "UPDATE repositories SET default_branch = %s, updated_at = now()"
            " WHERE id = %s AND installation_id = %s RETURNING is_active",
            (repo["default_branch"], *params),
        )
        row = await cur.fetchone()
        if row and row["is_active"]:
            # Code memory describes the old branch (§4.2).
            await queue.enqueue(conn, installation_id=iid, kind="repo_backfill",
                                payload={"repo_id": repo["id"]})
    elif action in ("archived", "unarchived"):
        await conn.execute(
            "UPDATE repositories SET is_active = %s, updated_at = now()"
            " WHERE id = %s AND installation_id = %s",
            (action == "unarchived", *params),
        )
        if action == "archived":
            await queue.cancel_pending(conn, installation_id=iid, repo_id=repo["id"])
    else:
        return f"ignored:repository.{action}"
    return f"repository:{action}"


# ---------------------------------------------------------------------------
# Pull requests (§4.3)
# ---------------------------------------------------------------------------

async def _pull_request(conn, settings, overrides, payload, action, ctx) -> str:
    iid = ctx["installation_id"]
    repo = payload["repository"]
    pr = payload["pull_request"]

    if action not in PR_OPEN_ACTIONS and action != "closed":
        return f"ignored:pull_request.{action}"
    if action == "edited" and "base" not in (payload.get("changes") or {}):
        return "ignored:pull_request.edited"

    await _upsert_repo(conn, settings, iid, repo)
    cur = await conn.execute(
        "SELECT is_active, default_branch FROM repositories WHERE id = %s", (repo["id"],)
    )
    repo_row = await cur.fetchone()

    head_repo = (pr.get("head") or {}).get("repo")
    is_fork = head_repo is None or head_repo.get("id") != repo["id"]
    reopening = action in PR_OPEN_ACTIONS
    cur = await conn.execute(
        """
        INSERT INTO pull_requests (installation_id, repo_id, pr_number, title, base_ref,
                                   status, head_sha, base_sha, is_fork, is_draft)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (repo_id, pr_number) DO UPDATE SET
            title = EXCLUDED.title,
            base_ref = EXCLUDED.base_ref,
            head_sha = EXCLUDED.head_sha,
            base_sha = EXCLUDED.base_sha,
            is_fork = EXCLUDED.is_fork,
            is_draft = EXCLUDED.is_draft,
            status = CASE
                WHEN NOT %s THEN 'closed'
                WHEN pull_requests.status = 'closed' THEN 'pending'
                ELSE pull_requests.status END,
            updated_at = now()
        RETURNING id, status, last_reviewed_sha
        """,
        (iid, repo["id"], pr["number"], pr.get("title") or "", pr["base"]["ref"],
         "pending" if reopening else "closed", pr["head"]["sha"], pr["base"]["sha"],
         is_fork, bool(pr.get("draft")), reopening),
    )
    row = await cur.fetchone()
    pr_id = row["id"]
    review_key = f"review:{repo['id']}:{pr['number']}"
    task_outcome = await task_intake.on_pull_request(conn, iid=iid, repo_id=repo["id"], pr=pr,
                                                     pr_id=pr_id, action=action)

    if action == "closed":
        await queue.cancel_pending(conn, installation_id=iid, serial_key=review_key,
                                   kind="review")
        merged = bool(pr.get("merged"))
        if merged and repo_row["is_active"] and pr["base"]["ref"] == repo_row["default_branch"]:
            merge = {"pr_number": pr["number"], "merge_sha": pr.get("merge_commit_sha")}
            for kind in ("code_memory_update", "wiki_memory_update"):
                await queue.enqueue(conn, installation_id=iid, kind=kind,
                                    payload={"repo_id": repo["id"], "merges": [merge]})
            return "pull_request:merged" + (f",{task_outcome}" if task_outcome else "")
        return "pull_request:closed" + (f",{task_outcome}" if task_outcome else "")

    # Review gate: first match wins.
    if not repo_row["is_active"]:
        return "gate:repo_inactive"
    if is_fork and not tenant_settings.allow_fork_prs(settings, overrides):
        await conn.execute(
            "UPDATE pull_requests SET status = 'skipped', error = 'fork_policy' WHERE id = %s",
            (pr_id,),
        )
        return "gate:fork_policy"
    if pr.get("draft") and not tenant_settings.include_drafts(settings, overrides):
        return "gate:draft"
    if pr["head"]["sha"] == row["last_reviewed_sha"]:
        if row["status"] == "pending":  # reopened without new commits
            await conn.execute(
                "UPDATE pull_requests SET status = 'completed' WHERE id = %s", (pr_id,)
            )
        return "gate:already_reviewed"

    await conn.execute(
        "UPDATE pull_requests SET status = 'pending', error = NULL WHERE id = %s", (pr_id,)
    )
    await queue.enqueue(
        conn, installation_id=iid, kind="review",
        payload={
            "repo_id": repo["id"],
            "pr_number": pr["number"],
            "pull_request_id": pr_id,
            "head_sha": pr["head"]["sha"],
            "base_sha": pr["base"]["sha"],
            "delivery_id": ctx["delivery_id"],
        },
    )
    return "review:enqueued"

