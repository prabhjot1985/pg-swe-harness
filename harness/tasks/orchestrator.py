"""Task Orchestrator jobs and loops (task-orchestrator/spec.md §3-§11).

* :func:`handle_task_start`: authorize, check eligibility and budgets, assemble context,
  insert the ``task_runs`` row and launch the sandbox. Holds a worker for seconds.
* :func:`handle_task_finalize`: guardrails on the reported bundle, fast-forward push,
  draft PR, status write-back. Holds a worker for seconds.
* :func:`reap`: deadlines, lost heartbeats, stuck reports, cancelled runs, orphans.
* :func:`on_review`: hands findings on agent PRs back as an iteration trigger.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import secrets
import tempfile
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml
from psycopg.types.json import Jsonb

from harness import spend, tenant_settings
from harness.agents.code import agent as code_agent
from harness.agents.code.agent import RepoRef
from harness.agents.code.workspace import GitError, Workspace
from harness.agents.contracts import CodeNeighbor, WikiGuardrailsPayload
from harness.agents.wiki import agent as wiki_agent
from harness.github.client import GitHubError
from harness.jobs import queue
from harness.jobs.errors import Defer
from harness.tasks import guardrails
from harness.tasks import intake as task_intake
from harness.tasks.sandbox import SandboxError, SandboxRef, SandboxSpec
from harness.tasks.sources import message, resolve_project_item, source_for
from harness.tasks.spec import (
    RUNNERS,
    TaskRunResult,
    render_instructions,
    render_prompt,
    sanitize_md,
)

log = logging.getLogger(__name__)

ACTIVE = ("starting", "running", "reporting")
SEVERITY_RANK = {"low": 0, "medium": 1, "high": 2, "critical": 3}
CONFIG_PATH = ".agentharness/config.yml"
PR_LABEL = "agent-authored"
CONCURRENCY_RETRY_S = 30


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def parse_config(raw: bytes | None) -> dict[str, Any]:
    """``.agentharness/config.yml`` at ``base_sha`` (§7.1): test/lint commands, size."""
    if not raw:
        return {}
    try:
        data = yaml.safe_load(raw.decode("utf-8", "replace")) or {}
    except yaml.YAMLError:
        log.warning("invalid .agentharness/config.yml; ignored")
        return {}
    if not isinstance(data, dict):
        return {}

    def commands(key: str) -> list[str]:
        v = data.get(key) or []
        v = [v] if isinstance(v, str) else v
        return [str(c)[:500] for c in v if isinstance(c, str | int)][:10]

    out: dict[str, Any] = {"test_commands": commands("test_commands"),
                           "lint_commands": commands("lint_commands")}
    if data.get("sandbox_size") in ("small", "medium", "large"):
        out["sandbox_size"] = data["sandbox_size"]
    return out


async def _load(conn, task_id: int, *, lock: bool = False) -> dict | None:
    cur = await conn.execute(
        f"""SELECT t.*, r.full_name, r.default_branch, r.is_active, r.embedding_status,
                   r.embedding_model, i.settings AS install_settings, i.github_api_url
            FROM tasks t JOIN repositories r ON r.id = t.repo_id
            JOIN installations i ON i.id = t.installation_id
            WHERE t.id = %s {'FOR UPDATE OF t' if lock else ''}""", (task_id,))
    return await cur.fetchone()


def _settings(ctx, task: dict) -> tenant_settings.TaskSettings:
    return tenant_settings.task_settings(
        ctx.settings, task["install_settings"], repo_full_name=task.get("full_name"))


async def _task_notice(ctx, task: dict, gh, reason: str) -> None:
    pr = f" (#{task['pr_number']})" if task.get("pr_number") else ""
    src = source_for(gh, task, task["full_name"])
    if reason.startswith("failed:"):
        await src.write_status("failed", _settings(ctx, task), detail=reason[7:])
        return
    await src.comment(message(reason, pr=pr))


# ---------------------------------------------------------------------------
# task_start
# ---------------------------------------------------------------------------

async def _create_from_project(ctx, gh) -> int | None:
    """Projects v2: resolve the item to its issue and create the task row."""
    p = ctx.job.payload
    resolved = await resolve_project_item(gh, p["project_item_id"])
    if resolved is None:
        return None
    async with ctx.pool.connection() as conn, conn.transaction():
        cur = await conn.execute(
            "SELECT id FROM repositories WHERE id = %s AND installation_id = %s",
            (resolved["repo_id"], ctx.job.installation_id))
        if await cur.fetchone() is None:
            return None
        await task_intake.start_or_restart(
            conn, ctx.settings, iid=ctx.job.installation_id,
            repo={"id": resolved["repo_id"]}, source="github_project",
            key=p["project_item_id"], url=resolved["url"], number=resolved["number"],
            title=resolved["title"], body=resolved["body"], actor=p["actor"],
            project_item=resolved["project_item"])
        cur = await conn.execute(
            "SELECT id FROM tasks WHERE installation_id = %s AND source = 'github_project'"
            " AND source_key = %s", (ctx.job.installation_id, p["project_item_id"]))
        return (await cur.fetchone())["id"]


async def _feedback(gh, repo: str, items: list[dict], pr_number: int | None) -> list[dict]:
    """Fill in what webhooks don't carry: CI failure details, unresolved threads."""
    out = []
    for item in items:
        item = dict(item)
        if item.get("trigger") == "ci_failure" and "checks" not in item:
            checks = []
            for run in await gh.suite_check_runs(repo, item["check_suite_id"]):
                if run.get("conclusion") not in ("failure", "timed_out"):
                    continue
                output = run.get("output") or {}
                log_text = "\n".join(filter(None, [output.get("title"), output.get("summary"),
                                                   output.get("text")]))
                for a in (await gh.check_run_annotations(repo, run["id"]))[:20]:
                    log_text += (f"\n{a.get('path')}:{a.get('start_line')}: "
                                 f"{a.get('message')}")
                checks.append({"name": run.get("name"), "log": log_text[-4000:]})
            item["checks"] = checks
        if item.get("trigger") == "pr_comment" and pr_number and "threads" not in item:
            try:
                threads = await gh.review_threads(repo, pr_number)
            except GitHubError:
                threads = []
            item["threads"] = [
                f"{t.get('path')}:{t.get('line')}: "
                f"{((t.get('comments') or {}).get('nodes') or [{}])[0].get('body', '')[:1000]}"
                for t in threads if not t.get("isResolved")][:20]
        out.append(item)
    return out


async def _context(ctx, task: dict, spec, ts) -> tuple[list[CodeNeighbor], WikiGuardrailsPayload]:
    """Code Agent task read path (code-agent §3A) and Wiki Agent lookup (§4)."""
    iid = task["installation_id"]
    agent = tenant_settings.agent_settings(
        ctx.settings, task["install_settings"], repo_full_name=task["full_name"])
    llm = ctx.metered(iid)
    repo = RepoRef(installation_id=iid, repo_id=task["repo_id"], full_name=task["full_name"],
                   default_branch=task["default_branch"],
                   embedding_status=task["embedding_status"],
                   embedding_model=task["embedding_model"])
    neighbors: list[CodeNeighbor] = []
    try:
        async with ctx.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT file_path, functional_summary FROM agent_code_embeddings"
                " WHERE installation_id = %s AND repo_id = %s AND file_path = ANY(%s)",
                (iid, task["repo_id"], spec.linked_files_hint))
            hinted = [CodeNeighbor(**r) for r in await cur.fetchall()]
        query = "\n".join([spec.title, *spec.acceptance_criteria, *spec.linked_files_hint])
        similar = []
        if repo.embedding_status == "ready":
            similar = await code_agent.neighbors(
                ctx.pool, llm, repo=repo, query=query, k=ts.code_context_k,
                exclude=[n.file_path for n in hinted],
                configured_model=ctx.settings.embedding_model)
        neighbors = (hinted + similar)[:max(ts.code_context_k, len(hinted))]
    except Exception:
        log.warning("code context failed; continuing without it", exc_info=True)
    try:
        wiki = await wiki_agent.guardrails(
            pool=ctx.pool, settings=ctx.settings, agent=agent, llm=llm, installation_id=iid,
            repo_id=task["repo_id"], title=spec.title, labels=spec.labels,
            paths=spec.linked_files_hint)
    except Exception:
        log.warning("wiki context failed; continuing without it", exc_info=True)
        wiki = WikiGuardrailsPayload(installation_id=iid, repo_id=task["repo_id"],
                                     retrieval_skipped_reason="error")
    return neighbors, wiki


async def handle_task_start(ctx) -> None:
    p, iid = ctx.job.payload, ctx.job.installation_id
    services = ctx.services
    if p.get("task_id") is None:  # Projects v2 item, not yet a task
        async with ctx.pool.connection() as conn:
            cur = await conn.execute("SELECT github_api_url FROM installations WHERE id = %s",
                                     (iid,))
            inst = await cur.fetchone()
        gh = services.github_for(iid, inst["github_api_url"])
        if p.get("trigger") == "notice":
            log.info("project draft item rejected", extra={"item": p["project_item_id"]})
            return
        task_id = await _create_from_project(ctx, gh)
        log.info("project item resolved", extra={"task_id": task_id})
        return  # start_or_restart enqueued the real task_start

    async with ctx.pool.connection() as conn:
        task = await _load(conn, p["task_id"])
    if task is None:
        return
    gh = services.github_for(iid, task["github_api_url"])
    ts = _settings(ctx, task)
    src = source_for(gh, task, task["full_name"])

    if p.get("trigger") == "notice":
        await _task_notice(ctx, task, gh, p.get("notice", "live"))
        return
    if task["status"] in ("cancelled", "pr_merged", "pr_closed"):
        return

    async with ctx.pool.connection() as conn, conn.transaction():
        cur = await conn.execute(
            "SELECT 1 FROM task_runs WHERE task_id = %s AND status IN"
            " ('starting', 'running', 'reporting')", (task["id"],))
        if await cur.fetchone() is not None:  # a run is active: hold the feedback
            if p.get("feedback"):
                await conn.execute(
                    "UPDATE tasks SET pending_feedback = pending_feedback || %s WHERE id = %s",
                    (Jsonb([{**f, "human": p.get("human")} for f in p["feedback"]]),
                     task["id"]))
            return

    # 1. Who triggered it (§3.3): automatic triggers ride on the original approval.
    if p.get("human", True) and p.get("actor") not in (None, "github"):
        perm = await gh.permission(task["full_name"], p["actor"])
        need = ts.min_trigger_permission
        if tenant_settings.PERMISSION_LEVELS.get(perm, 0) < \
                tenant_settings.PERMISSION_LEVELS.get(need, 3):
            await src.comment(message("unauthorized", perm=need))
            await _fail_task(ctx, task, "unauthorized", only_if_new=True)
            return

    # 2. Eligibility.
    if not task["is_active"] or not ts.enabled_for(task["full_name"]):
        await src.write_status("failed", ts, detail="agent tasks are not enabled for this "
                                                    "repository")
        await _fail_task(ctx, task, "not_enabled")
        return
    async with ctx.pool.connection() as conn:
        status = await spend.spend_status(conn, ctx.settings, iid)
    if status.over_ceiling:
        await src.comment(message("spend_ceiling"))
        await _fail_task(ctx, task, "spend_ceiling")
        return
    if not await src.is_still_wanted():
        async with ctx.pool.connection() as conn, conn.transaction():
            await task_intake.cancel(conn, task, reason="item_closed")
        return

    # 3. Iteration and spend budget (§9).
    allowance = ts.max_iterations + task["extra_iterations"]
    budget = ts.max_usd_per_run * (ts.total_budget_multiplier + task["extra_iterations"])
    if task["iterations"] >= allowance or Decimal(task["spend_usd"]) >= budget:
        await _exhaust(ctx, task, src, ts, p.get("feedback") or [])
        return

    # 4. Sandbox concurrency (§11): back to pending without using an attempt.
    async with ctx.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT count(*) FILTER (WHERE installation_id = %s) AS mine, count(*) AS total"
            " FROM task_runs WHERE status IN ('starting', 'running')", (iid,))
        counts = await cur.fetchone()
    if counts["mine"] >= ts.max_concurrent_sandboxes_per_install or \
            counts["total"] >= ctx.settings.task_max_concurrent_sandboxes:
        raise Defer(datetime.now(UTC) + timedelta(seconds=CONCURRENCY_RETRY_S),
                    "sandbox_concurrency")

    # 5. Spec, base and config at base_sha.
    base_branch = task["default_branch"]
    base_sha = await gh.branch_head(task["full_name"], base_branch)
    if base_sha is None:
        raise RuntimeError(f"base branch {base_branch} not found")
    branch_head = await gh.branch_head(task["full_name"], task["branch"])
    start_sha = branch_head or base_sha
    async with ctx.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT file_path FROM agent_code_embeddings WHERE installation_id = %s AND"
            " repo_id = %s", (iid, task["repo_id"]))
        known = {r["file_path"] for r in await cur.fetchall()}
        embeddings_warning: str | None = None
        embeddings_meta: dict[str, Any] | None = None
        if not known or task["embedding_status"] != "ready":
            cur = await conn.execute(
                "SELECT status, count(*) AS n FROM jobs"
                " WHERE installation_id = %s AND kind = 'repo_backfill' AND serial_key = %s"
                " GROUP BY status",
                (iid, f"code:{task['repo_id']}"))
            job_counts = {r["status"]: int(r["n"]) for r in await cur.fetchall()}
            dead_backfills = job_counts.get("dead", 0)
            active_backfills = job_counts.get("pending", 0) + job_counts.get("running", 0)
            if not known:
                embeddings_warning = (
                    f"agent_code_embeddings is empty for {task['full_name']} "
                    f"(embedding_status={task['embedding_status']}, "
                    f"dead_backfills={dead_backfills}, active_backfills={active_backfills}); "
                    f"{RUNNERS[ts.runner]} will omit Related files hints — retry or run "
                    f"repo_backfill"
                )
            else:
                embeddings_warning = (
                    f"code index for {task['full_name']} is {task['embedding_status']} "
                    f"(not ready; {len(known)} indexed files); semantic Related files hints "
                    f"are skipped until repo_backfill completes"
                )
            embeddings_meta = {
                "warning": "code_embeddings_not_ready",
                "embeddings_count": len(known),
                "embedding_status": task["embedding_status"],
                "dead_backfills": dead_backfills,
                "active_backfills": active_backfills,
            }
            log.warning(
                "task starting without ready code embeddings",
                extra={
                    "task_id": task["id"],
                    "installation_id": iid,
                    "repo_id": task["repo_id"],
                    "repo": task["full_name"],
                    "embedding_status": task["embedding_status"],
                    "embeddings_count": len(known),
                    "dead_backfills": dead_backfills,
                    "active_backfills": active_backfills,
                },
            )
    spec = await src.fetch_spec(base_branch=base_branch, ts=ts,
                                bot_login=services.bot_login, known_paths=known)
    config = parse_config(await gh.file_at(task["full_name"], CONFIG_PATH, base_sha))
    feedback = await _feedback(gh, task["full_name"],
                               [*(task["pending_feedback"] or []), *(p.get("feedback") or [])],
                               task["pr_number"])
    neighbors, wiki = await _context(ctx, task, spec, ts)

    runner = ts.runner
    instructions = render_instructions(
        forbidden_paths=ts.forbidden_paths, org_rules=wiki.org_rules,
        repo_rules=wiki.repo_rules, neighbors=neighbors,
        test_commands=config.get("test_commands", []),
        lint_commands=config.get("lint_commands", []))
    prompt = render_prompt(spec, source=task["source"], feedback=feedback)
    size = config.get("sandbox_size", ts.sandbox_size)
    if tenant_settings.SANDBOX_SIZES.index(size) > tenant_settings.SANDBOX_SIZES.index(
            ts.sandbox_size):
        size = ts.sandbox_size  # capped by the tenant's tier

    # 6. The run row, committed before launch so callbacks find it.
    token = secrets.token_urlsafe(32)
    now = datetime.now(UTC)
    deadline = now + timedelta(seconds=ts.max_wall_clock_s)
    trigger = p.get("trigger", "intake")
    if trigger not in ("intake", "review_findings", "ci_failure", "pr_comment",
                       "branch_moved", "retry"):
        trigger = "retry"
    run_spec = {
        "repo_clone_url": f"{gh.git_host}/{task['full_name']}.git",
        "base_sha": base_sha, "start_sha": start_sha, "branch": task["branch"],
        "branch_existed": branch_head is not None,
        "runner": runner, "model": ts.model, "max_turns": ts.max_turns,
        "thinking_budget": ts.thinking_budget,
        "prompt": prompt, "instructions_file": RUNNERS[runner],
        "instructions_section": instructions, "setup_timeout_s": ts.setup_timeout_s,
        "deadline_epoch": deadline.timestamp(), "in_run_test_retries": ts.in_run_test_retries,
        "test_commands": config.get("test_commands", []),
        "lint_commands": config.get("lint_commands", []),
        "max_patch_bytes": ts.max_patch_bytes,
    }
    async with ctx.pool.connection() as conn, conn.transaction():
        locked = await _load(conn, task["id"], lock=True)
        if locked is None or locked["status"] in ("cancelled", "pr_merged", "pr_closed"):
            return
        cur = await conn.execute(
            "SELECT count(*) AS n FROM task_runs WHERE task_id = %s AND iteration = %s",
            (task["id"], task["iterations"]))
        attempt = (await cur.fetchone())["n"]
        cur = await conn.execute(
            """
            INSERT INTO task_runs (installation_id, task_id, iteration, attempt, trigger,
                                   runner, runner_version, model, sandbox_provider, base_sha,
                                   start_sha, run_token_hash, run_spec, feedback, budget_usd,
                                   deadline_at)
            VALUES (%s, %s, %s, %s, %s, %s, 'unknown', %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (iid, task["id"], task["iterations"], attempt, trigger, runner, ts.model,
             services.sandbox.name, base_sha, start_sha, token_hash(token), Jsonb(run_spec),
             Jsonb(feedback), min(ts.max_usd_per_run, budget - Decimal(task["spend_usd"])),
             deadline))
        run_id = (await cur.fetchone())["id"]
        await conn.execute(
            "INSERT INTO task_run_events (installation_id, task_id, run_id, kind, phase,"
            " message, meta) VALUES (%s, %s, %s, 'status', 'starting', %s, %s)",
            (iid, task["id"], run_id,
             f"Queued run (runner={runner}, model={ts.model}, trigger={trigger})",
             Jsonb({"runner": runner, "model": ts.model, "trigger": trigger})),
        )
        if embeddings_warning is not None:
            await conn.execute(
                "INSERT INTO task_run_events (installation_id, task_id, run_id, kind, phase,"
                " message, meta) VALUES (%s, %s, %s, 'status', 'starting', %s, %s)",
                (iid, task["id"], run_id, f"Warning: {embeddings_warning}"[:500],
                 Jsonb(embeddings_meta or {})),
            )
        await conn.execute(
            "UPDATE tasks SET status = 'running', spec = %s, pending_feedback = '[]',"
            " last_error = NULL, updated_at = now() WHERE id = %s",
            (Jsonb({**spec.model_dump(mode="json"),
                    "instructions_untrusted": spec.instructions_untrusted}), task["id"]))
        await queue.complete(conn, ctx.job)
        ctx.finished = True

    # 7. Launch. A failure here is an infrastructure failure: a new attempt (§11).
    try:
        git_token = await gh.scoped_token(task["full_name"], {"contents": "read"})
        ref = await services.sandbox.launch(SandboxSpec(
            run_id=run_id, image=ctx.settings.sandbox_image, size=size,
            disk_gib=ts.sandbox_disk_gib, timeout_s=ts.max_wall_clock_s,
            labels={"pg-swe-harness.task": str(task["id"])},
            env=_sandbox_env(ctx.settings, run_id, token, git_token)))
    except (SandboxError, GitHubError) as exc:
        await _infra_failure(ctx, task, run_id, f"launch_failed: {exc}"[:300])
        return
    async with ctx.pool.connection() as conn, conn.transaction():
        await conn.execute("UPDATE task_runs SET sandbox_ref = %s WHERE id = %s",
                           (ref.ref, run_id))
        await conn.execute(
            "INSERT INTO task_run_events (installation_id, task_id, run_id, kind, phase,"
            " message, meta) VALUES (%s, %s, %s, 'status', 'launched', %s, %s)",
            (iid, task["id"], run_id, f"Sandbox launched ({ref.provider}: {ref.ref[:40]})",
             Jsonb({"provider": ref.provider, "sandbox_ref": ref.ref})),
        )
    if task["iterations"] == 0 and trigger == "intake":
        await src.write_status("started", ts, run=run_id)
    elif task["pr_number"]:
        await src.comment(message("iterating", run=run_id, trigger=trigger.replace("_", " ")),
                          on_pr=task["pr_number"])
    log.info("task run launched", extra={"task_id": task["id"], "run_id": run_id,
                                         "trigger": trigger, "runner": runner})


def _sandbox_env(settings, run_id: int, token: str, git_token: str) -> dict[str, str]:
    env = {"HARNESS_RUN_ID": str(run_id), "HARNESS_RUN_TOKEN": token,
           "HARNESS_CALLBACK_URL": settings.sandbox_callback_url,
           "HARNESS_GATEWAY_URL": settings.sandbox_gateway_url,
           "HARNESS_GIT_TOKEN": git_token}
    if settings.sandbox_proxy_url:
        # The proxy authenticates the run, so it can apply the tenant's allowlist.
        proxy = settings.sandbox_proxy_url.replace("://", f"://run:{token}@", 1)
        no_proxy = ",".join(filter(None, [_host(settings.sandbox_callback_url),
                                          _host(settings.sandbox_gateway_url)]))
        env.update(HTTPS_PROXY=proxy, HTTP_PROXY=proxy, NO_PROXY=no_proxy,
                   https_proxy=proxy, http_proxy=proxy, no_proxy=no_proxy)
    return env


def _host(url: str) -> str:
    from urllib.parse import urlparse

    return urlparse(url).hostname or ""


async def _fail_task(ctx, task: dict, reason: str, *, only_if_new: bool = False) -> None:
    async with ctx.pool.connection() as conn, conn.transaction():
        await conn.execute(
            "UPDATE tasks SET status = 'failed', last_error = %s, updated_at = now()"
            f" WHERE id = %s {'AND iterations = 0' if only_if_new else ''}"
            " AND status NOT IN ('cancelled', 'pr_merged', 'pr_closed')",
            (reason, task["id"]))
        if only_if_new and task["iterations"] > 0:  # an existing PR keeps its state
            await conn.execute(
                "UPDATE tasks SET status = 'awaiting_review' WHERE id = %s AND status ="
                " 'iterating'", (task["id"],))


async def _exhaust(ctx, task: dict, src, ts, feedback: list[dict]) -> None:
    async with ctx.pool.connection() as conn, conn.transaction():
        await conn.execute("UPDATE tasks SET status = 'budget_exhausted', updated_at = now()"
                           " WHERE id = %s", (task["id"],))
    from harness.tasks.spec import render_feedback

    detail = render_feedback(feedback)[:3000] or "No outstanding feedback was recorded."
    await src.write_status("budget_exhausted", ts, detail=detail)


async def _infra_failure(ctx, task: dict, run_id: int, reason: str) -> None:
    """Mark the run failed and retry the same iteration as a new attempt (§11)."""
    async with ctx.pool.connection() as conn, conn.transaction():
        await conn.execute(
            "UPDATE task_runs SET status = 'failed', current_phase = 'failed',"
            " failure_reason = %s, finished_at = now()"
            " WHERE id = %s AND status IN ('starting', 'running', 'reporting')",
            (reason, run_id))
        await conn.execute(
            "INSERT INTO task_run_events (installation_id, task_id, run_id, kind, phase,"
            " message) VALUES (%s, %s, %s, 'error', 'failed', %s)",
            (task["installation_id"], task["id"], run_id, reason[:500]),
        )
        await _retry_or_fail(conn, ctx.settings, task["id"], reason)


async def _retry_or_fail(conn, settings, task_id: int, reason: str) -> None:
    cur = await conn.execute(
        "SELECT t.iterations, t.status, t.installation_id, (SELECT count(*) FROM task_runs r"
        " WHERE r.task_id = t.id AND r.iteration = t.iterations) AS attempts,"
        " (SELECT r.trigger FROM task_runs r WHERE r.task_id = t.id ORDER BY r.id DESC"
        "  LIMIT 1) AS last_trigger, (SELECT r.feedback FROM task_runs r WHERE"
        "  r.task_id = t.id ORDER BY r.id DESC LIMIT 1) AS last_feedback"
        " FROM tasks t WHERE t.id = %s FOR UPDATE", (task_id,))
    t = await cur.fetchone()
    if t is None or t["status"] in ("cancelled", "pr_merged", "pr_closed"):
        return
    if t["attempts"] < settings.task_max_infra_attempts:
        await queue.enqueue(conn, installation_id=t["installation_id"], kind="task_start",
                            payload={"task_id": task_id, "trigger": "retry", "actor": "github",
                                     "human": False, "feedback": t["last_feedback"] or []},
                            run_at=datetime.now(UTC) + queue.backoff(t["attempts"]))
        await conn.execute("UPDATE tasks SET status = 'iterating' WHERE id = %s"
                           " AND status = 'running'", (task_id,))
        return
    await conn.execute("UPDATE tasks SET status = 'failed', last_error = %s, updated_at = now()"
                       " WHERE id = %s", (reason[:500], task_id))
    await queue.enqueue(conn, installation_id=t["installation_id"], kind="task_start",
                        payload={"task_id": task_id, "trigger": "notice", "actor": "github",
                                 "human": False, "feedback": [],
                                 "notice": f"failed:{reason[:200]}"})


# ---------------------------------------------------------------------------
# task_finalize
# ---------------------------------------------------------------------------

async def _load_run(conn, run_id: int, *, lock: bool = False) -> dict | None:
    cur = await conn.execute(
        f"SELECT * FROM task_runs WHERE id = %s {'FOR UPDATE' if lock else ''}", (run_id,))
    return await cur.fetchone()


async def _record_run_event(pool, *, installation_id: int, task_id: int, run_id: int,
                            kind: str, phase: str, message: str,
                            meta: dict | None = None, update_phase: bool = True) -> None:
    async with pool.connection() as conn, conn.transaction():
        if update_phase:
            await conn.execute(
                "UPDATE task_runs SET current_phase = %s WHERE id = %s AND status = 'reporting'",
                (phase[:40], run_id))
        await conn.execute(
            "INSERT INTO task_run_events (installation_id, task_id, run_id, kind, phase,"
            " message, meta) VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (installation_id, task_id, run_id, kind, phase[:40], message[:500],
             Jsonb(meta or {})),
        )


def pr_body(task: dict, run: dict, result: TaskRunResult, outcome: guardrails.Outcome,
            ts) -> str:
    lines = [f"Agent-authored change for {task['source_url'] or task['source_key']}.", ""]
    if outcome.flags:
        lines += ["> [!WARNING]", *(f"> {sanitize_md(f, 500)}" for f in outcome.flags), ""]
    lines += ["### Summary", "", sanitize_md(result.summary_md) or "_No summary given._", ""]
    if result.acceptance_criteria_status:
        lines += ["### Acceptance criteria", "", "| Criterion | Met | Evidence |",
                  "|---|---|---|"]
        for c in result.acceptance_criteria_status:
            met = {True: "yes", False: "no", None: "?"}[c.met]
            lines.append(f"| {sanitize_md(c.criterion, 300).replace('|', '/')} | {met} | "
                         f"{sanitize_md(c.evidence, 300).replace('|', '/')} |")
        lines.append("")
    v = result.verification
    lines += ["### Verification (advisory: CI on this branch is authoritative)", "",
              f"- tests: **{v.tests}**"
              + (f" (`{sanitize_md(v.test_command, 200)}`)" if v.test_command else ""),
              f"- lint: **{v.lint}**", f"- in-run retries: {v.in_run_retries_used}", ""]
    lines += [f"Runner `{run['runner']}` {sanitize_md(result.runner_version or '', 60)}, "
              f"model `{run['model']}`, cost ${Decimal(run['cost_usd']):.2f}.", ""]
    if task["source"] in ("github_issue", "github_project") and task["source_number"]:
        lines.append(f"Closes #{task['source_number']}")
    lines.append(f"\n<!-- pg-swe-harness:task_id={task['id']} -->")
    return "\n".join(lines)


async def handle_task_finalize(ctx) -> None:
    run_id = ctx.job.payload["run_id"]
    async with ctx.pool.connection() as conn:
        run = await _load_run(conn, run_id)
        task = await _load(conn, run["task_id"]) if run else None
    if run is None or task is None or run["status"] != "reporting":
        return
    gh = ctx.services.github_for(task["installation_id"], task["github_api_url"])
    ts = _settings(ctx, task)
    src = source_for(gh, task, task["full_name"])

    # 1. Fence: still reporting, task not cancelled, item still wanted.
    if task["status"] == "cancelled" or not await src.is_still_wanted():
        await _finish_run(ctx, run, task, run_status="cancelled", reason="not_wanted",
                          task_status=None, count=False)
        return
    result = TaskRunResult.model_validate(run["result"] or {"exit_reason": "error"})
    spec = run["run_spec"]

    if result.exit_reason == "setup_failed":
        await _finish_run(ctx, run, task, run_status="failed", reason="setup_failed",
                          task_status="failed", count=True)
        await src.write_status("setup_failed", ts, detail=sanitize_md(result.log_excerpt, 3000))
        return
    if result.exit_reason == "budget_exceeded":
        await _finish_run(ctx, run, task, run_status="budget_exceeded",
                          reason="budget_exceeded", task_status="budget_exhausted", count=True)
        await src.write_status("budget_exhausted", ts, detail="The run hit its spend limit.")
        return
    if run["patch"] is None:
        await _finish_run(ctx, run, task, run_status="failed", reason="no_changes",
                          task_status=_after_failure(task), count=True)
        await src.write_status("no_changes", ts,
                               detail=sanitize_md(result.summary_md, 4000) or "(none)")
        return

    # 2. Guardrails on the bundle, in a workspace that can push to this one repo.
    await _record_run_event(
        ctx.pool, installation_id=task["installation_id"], task_id=task["id"], run_id=run["id"],
        kind="status", phase="guardrails",
        message="Verifying patch bundle and running diff guardrails",
    )
    ws: Workspace = await ctx.services.open_push_workspace(gh, task["full_name"])
    try:
        await ws.fetch_commits([spec["start_sha"]], [f"refs/heads/{spec['branch']}",
                                                     f"refs/heads/{task['default_branch']}"])
        with tempfile.TemporaryDirectory(prefix="harness-bundle-") as tmp:
            path = Path(tmp) / "run.bundle"
            path.write_bytes(bytes(run["patch"]))
            try:
                await ws.git("bundle", "verify", "-q", str(path))
                unbundled = (await ws.git("bundle", "unbundle", str(path))).decode(
                    "utf-8", "replace"
                )
                want_ref = f"refs/heads/{spec['branch']}"
                bundle_sha = next(
                    (parts[0] for line in unbundled.splitlines()
                     if len(parts := line.split()) >= 2 and parts[1] == want_ref),
                    None,
                )
                if not bundle_sha:
                    raise GitError(f"bundle missing {want_ref}")
                await ws.git("update-ref", "refs/harness/run", bundle_sha)
            except GitError as exc:
                await _reject(ctx, run, task, src, ts, guardrails.Outcome(
                    "rejected", spec["start_sha"], "guardrail:bad_bundle",
                    [str(exc)[:200]]), result)
                return
        head = await ws.rev_parse("refs/harness/run")
        outcome = await guardrails.check(ws, start_sha=spec["start_sha"], head_sha=head, ts=ts)
        if outcome.verdict == "rejected":
            await _reject(ctx, run, task, src, ts, outcome, result)
            return
        if outcome.verdict == "no_changes":
            await _finish_run(ctx, run, task, run_status="failed", reason="no_changes",
                              task_status=_after_failure(task), count=True,
                              verification={"guardrails": outcome.as_json()})
            await src.write_status("no_changes", ts,
                                   detail=sanitize_md(result.summary_md, 4000) or "(none)")
            return
        await _record_run_event(
            ctx.pool, installation_id=task["installation_id"], task_id=task["id"],
            run_id=run["id"], kind="guardrails", phase="guardrails",
            message=f"Guardrails {outcome.verdict}"
                    + (f" ({len(outcome.flags)} warning(s))" if outcome.flags else ""),
            meta={"verdict": outcome.verdict, "flags": len(outcome.flags)},
        )

        # 3. Push, fast-forward only: the lease fails if a human moved the branch.
        await _record_run_event(
            ctx.pool, installation_id=task["installation_id"], task_id=task["id"],
            run_id=run["id"], kind="status", phase="publishing",
            message=f"Pushing branch {spec['branch']} to {task['full_name']}",
        )
        expected = spec["start_sha"] if spec.get("branch_existed") else ""
        push = await ws.git("push", "--porcelain", "origin",
                            f"{outcome.head_sha}:refs/heads/{spec['branch']}",
                            f"--force-with-lease=refs/heads/{spec['branch']}:{expected}",
                            check=False)
        pushed = push_succeeded(push.decode("utf-8", "replace"), spec["branch"])
    finally:
        ws.close()
    verification = {"sandbox": result.verification.model_dump(),
                    "guardrails": outcome.as_json()}
    if not pushed:
        await _branch_moved(ctx, run, task, result, verification)
        return

    # 4. Open or update the draft PR.
    pr_number, created = task["pr_number"], False
    if pr_number is None:
        owner = task["full_name"].split("/", 1)[0]
        existing = await gh.find_pull(task["full_name"], head_owner=owner,
                                      branch=spec["branch"])
        if existing is not None and existing.get("state") == "open":
            pr_number = existing["number"]
        else:
            await _record_run_event(
                ctx.pool, installation_id=task["installation_id"], task_id=task["id"],
                run_id=run["id"], kind="status", phase="publishing",
                message=f"Opening draft PR on {task['full_name']}",
            )
            title = f"[agent] {task['title']}"[:250]
            pr = await gh.create_pull(task["full_name"], title=title, head=spec["branch"],
                                      base=task["default_branch"],
                                      body=pr_body(task, run, result, outcome, ts))
            pr_number, created = pr["number"], True
            try:
                await gh.add_labels(task["full_name"], pr_number, [PR_LABEL])
            except GitHubError:
                log.warning("could not label agent PR", extra={"pr_number": pr_number})
    else:
        await src.comment(
            f"Pushed `{outcome.head_sha[:12]}` (run {run['id']}, {run['trigger']}).\n\n"
            + sanitize_md(result.summary_md, 4000)
            + ("\n\n> [!WARNING]\n" + "\n".join(f"> {sanitize_md(f, 500)}"
                                                 for f in outcome.flags)
               if outcome.flags else ""), on_pr=pr_number)

    # 5 + 6. Persist (fenced), then write status back.
    persisted = await _finish_run(
        ctx, run, task, run_status="succeeded", reason=None, task_status="awaiting_review",
        count=True, verification=verification, pushed_sha=outcome.head_sha,
        pr={"number": pr_number, "head_sha": outcome.head_sha, "base_sha": spec["base_sha"],
            "branch": spec["branch"], "title": f"[agent] {task['title']}"[:250]})
    if persisted and created:
        await src.write_status("pr_open", ts, pr_number=pr_number)
    log.info("task run published", extra={"task_id": task["id"], "run_id": run["id"],
                                          "pr_number": pr_number, "flags": len(outcome.flags)})


def push_succeeded(porcelain: str, branch: str) -> bool:
    """``git push --porcelain``: ``<flag>\t<src>:<dst>\t<summary>`` per ref; ``!`` is a
    rejection (including a failed lease)."""
    for line in porcelain.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2 and parts[1].endswith(f":refs/heads/{branch}"):
            return parts[0] in (" ", "*", "+", "=")
    return False


def _after_failure(task: dict) -> str:
    """An agent failure on a task with an open PR leaves the PR in review."""
    return "awaiting_review" if task["pr_number"] else "failed"


async def _reject(ctx, run, task, src, ts, outcome: guardrails.Outcome,
                  result: TaskRunResult) -> None:
    await _finish_run(ctx, run, task, run_status="rejected", reason=outcome.reason,
                      task_status=_after_failure(task), count=True,
                      verification={"sandbox": result.verification.model_dump(),
                                    "guardrails": outcome.as_json()})
    detail = f"{outcome.reason}: {', '.join(outcome.details[:5])}"
    await src.write_status("rejected", ts, detail=sanitize_md(detail, 1000))


async def _branch_moved(ctx, run, task, result: TaskRunResult, verification: dict) -> None:
    """A human pushed during the run: never force-push; iterate from the new head."""
    await _finish_run(ctx, run, task, run_status="succeeded", reason="branch_moved",
                      task_status=None, count=False, verification=verification)
    async with ctx.pool.connection() as conn, conn.transaction():
        fresh = await _load(conn, task["id"], lock=True)
        await task_intake.request_iteration(
            conn, ctx.settings, fresh, trigger="branch_moved", actor="github", human=False,
            feedback={"trigger": "branch_moved", "summary": result.summary_md[:4000]})


async def _finish_run(ctx, run: dict, task: dict, *, run_status: str, reason: str | None,
                      task_status: str | None, count: bool, verification: dict | None = None,
                      pushed_sha: str | None = None, pr: dict | None = None) -> bool:
    """One fenced transaction: run, task (and PR row), job done; then pending feedback."""
    async with ctx.pool.connection() as conn, conn.transaction():
        cur = await conn.execute(
            "UPDATE task_runs SET status = %s, current_phase = %s, failure_reason = %s,"
            " finished_at = now(), verification = COALESCE(%s, verification),"
            " result = CASE WHEN %s::text IS NULL THEN result"
            "   ELSE result || jsonb_build_object('pushed_sha', %s::text) END"
            " WHERE id = %s AND status = 'reporting'",
            (run_status, "done" if run_status == "succeeded" else run_status,
             reason, Jsonb(verification) if verification else None, pushed_sha,
             pushed_sha, run["id"]))
        if cur.rowcount == 0:
            return False
        summary_msg = (
            f"Submitted PR #{pr['number']}" if pr is not None
            else f"Run finished ({run_status}" + (f": {reason}" if reason else "") + ")"
        )
        await conn.execute(
            "INSERT INTO task_run_events (installation_id, task_id, run_id, kind, phase,"
            " message, meta) VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (task["installation_id"], task["id"], run["id"],
             "status" if pr is not None or run_status not in ("rejected",) else "guardrails",
             "done" if run_status == "succeeded" else run_status,
             summary_msg[:500],
             Jsonb({"run_status": run_status, "reason": reason,
                    "pr_number": pr["number"] if pr else None,
                    "pushed_sha": pushed_sha})),
        )
        pr_id = None
        if pr is not None:
            cur = await conn.execute(
                """
                INSERT INTO pull_requests (installation_id, repo_id, pr_number, title, base_ref,
                                           status, head_sha, base_sha, is_draft,
                                           is_agent_authored)
                VALUES (%s, %s, %s, %s, %s, 'pending', %s, %s, true, true)
                ON CONFLICT (repo_id, pr_number) DO UPDATE SET is_agent_authored = true
                RETURNING id
                """,
                (task["installation_id"], task["repo_id"], pr["number"], pr["title"],
                 task["default_branch"], pr["head_sha"], pr["base_sha"]))
            pr_id = (await cur.fetchone())["id"]
        cur = await conn.execute(
            """
            UPDATE tasks SET status = COALESCE(%s, status),
                   iterations = iterations + %s,
                   pull_request_id = COALESCE(%s, pull_request_id),
                   pr_number = COALESCE(%s, pr_number),
                   last_error = CASE WHEN %s::text IS NULL THEN last_error ELSE %s END,
                   updated_at = now()
            WHERE id = %s AND status NOT IN ('cancelled', 'pr_merged', 'pr_closed')
            RETURNING *
            """,
            (task_status, 1 if count else 0, pr_id, pr["number"] if pr else None,
             reason if run_status != "succeeded" else None, reason, task["id"]))
        updated = await cur.fetchone()
        await queue.complete(conn, ctx.job)
        ctx.finished = True
        if updated is not None and updated["pending_feedback"] and task_status:
            held = updated["pending_feedback"]
            await conn.execute("UPDATE tasks SET pending_feedback = '[]' WHERE id = %s",
                               (task["id"],))
            human = any(f.get("human") for f in held)
            fresh = await _load(conn, task["id"], lock=True)
            first = next((f for f in held if f.get("trigger")), {"trigger": "retry"})
            await task_intake.request_iteration(
                conn, ctx.settings, fresh, trigger=first["trigger"],
                actor=first.get("actor", "github"), human=human, feedback=first)
            rest = [f for f in held if f is not first]
            if rest:
                await conn.execute(
                    "UPDATE jobs SET payload = jsonb_set(payload, '{feedback}',"
                    " payload->'feedback' || %s) WHERE serial_key = %s AND status = 'pending'",
                    (Jsonb(rest), f"task:{task['id']}"))
    return True


# ---------------------------------------------------------------------------
# Iteration trigger from the Review Agent (§9, review-agent §4.3)
# ---------------------------------------------------------------------------

async def on_review(pool, settings, *, installation_id: int, pull_request_id: int,
                    head_sha: str, findings: list[dict]) -> str | None:
    async with pool.connection() as conn, conn.transaction():
        cur = await conn.execute(
            "SELECT t.*, i.settings AS install_settings FROM tasks t JOIN installations i"
            " ON i.id = t.installation_id WHERE t.installation_id = %s AND"
            " t.pull_request_id = %s FOR UPDATE OF t", (installation_id, pull_request_id))
        task = await cur.fetchone()
        if task is None:
            return None
        ts = tenant_settings.task_settings(settings, task["install_settings"])
        floor = SEVERITY_RANK.get(ts.autofix_min_severity, 2)
        serious = [f for f in findings if SEVERITY_RANK.get(f.get("severity"), 0) >= floor]
        if not serious:
            return "review:no_autofix_findings"
        return await task_intake.request_iteration(
            conn, settings, task, trigger="review_findings", actor="github", human=False,
            feedback={"trigger": "review_findings", "head_sha": head_sha,
                      "findings": [{k: f.get(k) for k in ("file", "line_start", "line_end",
                                                          "severity", "title", "body")}
                                   for f in serious]})


# ---------------------------------------------------------------------------
# Sandbox reaper (§11)
# ---------------------------------------------------------------------------

async def reap(pool, settings, provider) -> dict[str, int]:
    counts = {"timed_out": 0, "sandbox_exited": 0, "finalize_enqueued": 0, "cancelled": 0,
              "orphans": 0}
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT id, task_id, status, sandbox_ref, sandbox_provider, deadline_at,"
            " COALESCE(last_heartbeat_at, started_at, created_at) AS seen, iteration"
            " FROM task_runs WHERE status IN ('starting', 'running')")
        active = await cur.fetchall()
        cur = await conn.execute(
            "SELECT r.id, r.installation_id FROM task_runs r WHERE r.status = 'reporting'"
            " AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.kind = 'task_finalize' AND"
            " j.status IN ('pending', 'running') AND j.payload->>'run_id' = r.id::text)")
        stuck = await cur.fetchall()
        cur = await conn.execute(
            "SELECT id, sandbox_ref, sandbox_provider FROM task_runs WHERE status ="
            " 'cancelled' AND finished_at IS NULL")
        cancelled = await cur.fetchall()
    now = datetime.now(UTC)
    beat = timedelta(seconds=settings.task_heartbeat_timeout_s)
    for run in active:
        ref = SandboxRef(run["sandbox_provider"], run["sandbox_ref"] or "", run["id"])
        if now > run["deadline_at"]:
            await _terminate(provider, ref)
            await _end_active(pool, settings, run, "timed_out", "deadline", retry_once=True)
            counts["timed_out"] += 1
            continue
        stopped = False
        if run["sandbox_ref"]:
            stopped = await provider.status(ref) == "stopped"
        if stopped or now - run["seen"] > beat:
            await _terminate(provider, ref)
            await _end_active(pool, settings, run, "failed", "sandbox_exited",
                              retry_once=False)
            counts["sandbox_exited"] += 1
    for run in stuck:
        async with pool.connection() as conn, conn.transaction():
            await queue.enqueue(conn, installation_id=run["installation_id"],
                                kind="task_finalize", payload={"run_id": run["id"]})
        counts["finalize_enqueued"] += 1
    for run in cancelled:
        if run["sandbox_ref"]:
            await _terminate(provider, SandboxRef(run["sandbox_provider"], run["sandbox_ref"],
                                                  run["id"]))
        async with pool.connection() as conn, conn.transaction():
            await conn.execute("UPDATE task_runs SET finished_at = now() WHERE id = %s",
                               (run["id"],))
        counts["cancelled"] += 1
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT id FROM task_runs WHERE status IN"
                                 " ('starting', 'running', 'reporting')")
        live = {r["id"] for r in await cur.fetchall()}
    for ref in await provider.list_running():
        if ref.run_id is None or ref.run_id not in live:
            await _terminate(provider, ref)
            counts["orphans"] += 1
    return counts


async def _terminate(provider, ref: SandboxRef) -> None:
    if not ref.ref:
        return
    try:
        await provider.terminate(ref)
    except Exception:
        log.warning("sandbox terminate failed", exc_info=True, extra={"run_id": ref.run_id})


async def _end_active(pool, settings, run: dict, status: str, reason: str, *,
                      retry_once: bool) -> None:
    async with pool.connection() as conn, conn.transaction():
        cur = await conn.execute(
            "UPDATE task_runs SET status = %s, failure_reason = %s, finished_at = now()"
            " WHERE id = %s AND status IN ('starting', 'running') RETURNING id",
            (status, reason, run["id"]))
        if await cur.fetchone() is None:
            return
        if retry_once:
            # Timeouts get one automatic retry of the iteration if none was made yet.
            cur = await conn.execute(
                "SELECT count(*) AS n FROM task_runs WHERE task_id = %s AND iteration = %s"
                " AND status = 'timed_out'", (run["task_id"], run["iteration"]))
            if (await cur.fetchone())["n"] > 1:
                await conn.execute(
                    "UPDATE tasks SET status = 'failed', last_error = 'timed_out',"
                    " iterations = iterations + 1, updated_at = now() WHERE id = %s"
                    " AND status NOT IN ('cancelled', 'pr_merged', 'pr_closed')",
                    (run["task_id"],))
                cur = await conn.execute("SELECT installation_id FROM tasks WHERE id = %s",
                                         (run["task_id"],))
                t = await cur.fetchone()
                await queue.enqueue(conn, installation_id=t["installation_id"],
                                    kind="task_start", payload={
                                        "task_id": run["task_id"], "trigger": "notice",
                                        "actor": "github", "human": False, "feedback": [],
                                        "notice": "failed:the run timed out twice"})
                return
        await _retry_or_fail(conn, settings, run["task_id"], reason)


def decode_bundle(b64: str) -> bytes:
    return base64.b64decode(b64, validate=True)
