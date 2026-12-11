"""Command line entry point: ``harness migrate | api | worker | eval | doctor``."""

from __future__ import annotations

import argparse
import asyncio
import json
import signal
import sys
import uuid
from pathlib import Path

from harness.config import get_settings
from harness.log import configure_logging

DEFAULT_CASES = Path("evals/cases/review")


def _migrate() -> None:
    from harness.db.migrate import migrate

    migrate(get_settings().database_url)


def _gateway(host: str, port: int) -> None:
    import uvicorn

    from harness.gateway.app import create_gateway

    uvicorn.run(create_gateway(), host=host, port=port, log_config=None, access_log=False)


def _egress(host: str, port: int) -> None:
    from harness.gateway.egress import serve

    asyncio.run(serve(get_settings(), host, port))


def _api(host: str, port: int) -> None:
    import uvicorn

    from harness.api.app import create_app

    uvicorn.run(create_app(), host=host, port=port, log_config=None, access_log=False)


async def _worker() -> None:
    from harness.db.pool import worker_pool
    from harness.services import build_services
    from harness.worker import Worker

    settings = get_settings()
    services = build_services(settings)
    pool = worker_pool(settings)
    await pool.open()
    worker = Worker(pool, settings, services=services)
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, worker.stop)
    try:
        await worker.run()
    finally:
        await pool.close()


async def _connect(settings):
    import psycopg
    from psycopg.rows import dict_row

    return await psycopg.AsyncConnection.connect(settings.database_url, row_factory=dict_row,
                                                 autocommit=True)


def _mine(args) -> int:
    from harness.evals import mine

    opts = mine.MineOptions(since=args.since, max_commits=args.max_commits,
                            max_bug_files=args.max_bug_files, max_bug_lines=args.max_bug_lines,
                            max_age_days=args.max_age_days)
    report = mine.mine(Path(args.repo), opts)
    written = mine.write_candidates(report, Path(args.out))
    print(f"examined {report.examined} fix commits: {len(report.candidates)} candidates, "
          f"{len(written)} new files in {args.out}")
    for reason, n in report.skipped.most_common():
        print(f"  skipped {n:4d}  {reason}")
    print("Curate each file (see its curation.checklist), set curation.status to 'accepted' "
          "and move it into evals/cases/review/<suite>/.")
    return 0


def _doctor(args) -> int:
    settings = get_settings()
    if not (settings.github_app_id and settings.github_private_key_path):
        print("HARNESS_GITHUB_APP_ID and HARNESS_GITHUB_PRIVATE_KEY_PATH must be set",
              file=sys.stderr)
        return 2
    key = Path(settings.github_private_key_path).read_text()
    return asyncio.run(_doctor_github(args, settings.github_app_id, key))


async def _doctor_github(args, app_id: str, key: str) -> int:
    from harness.github.app import GitHubApp
    from harness.github.requirements import check_app

    app = GitHubApp(app_id, key)
    try:
        grants = await check_app(app, args.api_url, installation_id=args.installation_id)
    finally:
        await app.aclose()
    for g in grants:
        print(f"{'OK  ' if g.ok else 'FAIL'} {g.subject}")
        for name, detail in g.missing_permissions.items():
            print(f"       permission {name}: {detail}")
        for event in g.missing_events:
            print(f"       event {event}: not subscribed")
    if not all(g.ok for g in grants):
        print("Fix the App's permissions and events (deploy/github-app-manifest.json); each "
              "installation's owner must then accept the new permissions.")
        return 1
    return 0


async def _eval(args, config: dict) -> int:
    from harness.evals import runner
    from harness.llm import build_models

    settings = get_settings()
    if args.eval_cmd == "run":
        candidate = args.candidate or f"cand-{uuid.uuid4().hex[:8]}"
        chat, embedder = build_models(settings)
        records = await runner.run_candidate(
            cases_root=Path(args.cases), suites=args.suite or None, settings=settings,
            overrides=config, chat=chat, embedder=embedder, runs=args.runs)
        print(runner.summarize(records))
        if args.save:
            conn = await _connect(settings)
            async with conn:
                await runner.save_runs(conn, candidate_id=candidate, config=config,
                                       records=records)
            print(f"saved as candidate {candidate}", file=sys.stderr)
        return 0
    if args.eval_cmd == "tasks":
        return await _eval_tasks(args, config, settings)
    agent = getattr(args, "agent", "review")
    conn = await _connect(settings)
    async with conn:
        if args.eval_cmd == "gate":
            cand = await runner.load_runs(conn, candidate_id=args.candidate, agent=agent)
            if not cand:
                print(f"no runs for candidate {args.candidate}", file=sys.stderr)
                return 2
            base = await runner.load_runs(conn, baseline=True, agent=agent)
            if agent == "task":
                from harness.evals import tasks as task_evals

                failures = task_evals.gate(cand, base, settings)
            else:
                failures = runner.gate(cand, base, settings)
            for f in failures:
                print(f"FAIL {f}")
            print("PASS (needs maintainer sign-off: harness eval promote)" if not failures
                  else "GATE FAILED")
            return 1 if failures else 0
        n = await runner.promote(conn, args.candidate, agent=agent)
        print(f"marked {n} runs of {args.candidate} as baseline")
        return 0 if n else 2


async def _eval_tasks(args, config: dict, settings) -> int:
    """Task suites x N runs; guardrails need nothing, resolve/no-op need docker."""
    from psycopg.types.json import Jsonb

    from harness.evals import tasks as task_evals

    candidate = args.candidate or f"cand-{uuid.uuid4().hex[:8]}"
    root = Path(args.cases)
    rows = []
    for suite in args.suite or list(task_evals.SUITES):
        cases = task_evals.load(root, suite)
        if not cases:
            continue
        for run in range(args.runs if suite != "guardrails" else 1):
            outcomes = []
            for name, case in cases:
                if suite == "guardrails":
                    outcomes.append(await task_evals.run_guardrail_case(name, case, settings))
                else:
                    outcomes.append(await asyncio.to_thread(
                        task_evals.run_sandbox_case, name, case, suite, settings, config))
            rows.append({"suite": suite, "run": run,
                         "metrics": task_evals.metrics(suite, outcomes),
                         "per_case": [o.as_json() for o in outcomes]})
    print(json.dumps([{k: r[k] for k in ("suite", "run", "metrics")} for r in rows], indent=2))
    for r in rows:
        for c in r["per_case"]:
            if not c["passed"]:
                print(f"FAIL {r['suite']}/{c['name']}: {c['detail'][:200]}", file=sys.stderr)
    if args.save:
        conn = await _connect(settings)
        async with conn:
            for r in rows:
                await conn.execute(
                    "INSERT INTO eval_runs (agent, suite, candidate_id, config, metrics,"
                    " per_case) VALUES ('task', %s, %s, %s, %s, %s)",
                    (r["suite"], candidate, Jsonb({**config, "run": r["run"]}),
                     Jsonb(r["metrics"]), Jsonb(r["per_case"])))
        print(f"saved as candidate {candidate}", file=sys.stderr)
    failed_guard = any(r["suite"] == "guardrails" and r["metrics"]["pass_rate"] != 1.0
                       for r in rows)
    return 1 if failed_guard else 0


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="harness")
    parser.add_argument("--log-level", default="INFO")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate", help="apply database migrations")
    api = sub.add_parser("api", help="run the API server")
    api.add_argument("--host", default="0.0.0.0")
    api.add_argument("--port", type=int, default=8080)
    sub.add_parser("worker", help="run a worker")
    gw = sub.add_parser("gateway", help="run the LLM gateway for sandboxes")
    gw.add_argument("--host", default="0.0.0.0")
    gw.add_argument("--port", type=int, default=8090)
    eg = sub.add_parser("egress-proxy", help="run the sandbox egress allowlist proxy")
    eg.add_argument("--host", default="0.0.0.0")
    eg.add_argument("--port", type=int, default=3128)

    ev = sub.add_parser("eval", help="offline review evals and the promotion gate")
    ev_sub = ev.add_subparsers(dest="eval_cmd", required=True)
    run = ev_sub.add_parser("run", help="run suites x 3 ablation modes x N runs")
    run.add_argument("--cases", default=str(DEFAULT_CASES))
    run.add_argument("--suite", action="append", help="suite name (repeatable); default all")
    run.add_argument("--config", help="JSON tenant-style overrides for the candidate")
    run.add_argument("--candidate", help="candidate id (default: random)")
    run.add_argument("--runs", type=int, default=3)
    run.add_argument("--save", action="store_true", help="write eval_runs to the database")
    g = ev_sub.add_parser("gate", help="check a saved candidate against the baseline")
    g.add_argument("--candidate", required=True)
    g.add_argument("--agent", choices=["review", "task"], default="review")
    p = ev_sub.add_parser("promote", help="mark a candidate's runs as the baseline")
    p.add_argument("--candidate", required=True)
    p.add_argument("--agent", choices=["review", "task"], default="review")
    t = ev_sub.add_parser("tasks", help="Task Orchestrator suites: guardrails, resolve, no-op")
    t.add_argument("--cases", default="evals/cases/task")
    t.add_argument("--suite", action="append", choices=["guardrails", "resolve", "no-op"])
    t.add_argument("--config", help="JSON tenant-style overrides (agent.runner, agent.model)")
    t.add_argument("--candidate")
    t.add_argument("--runs", type=int, default=3)
    t.add_argument("--save", action="store_true")
    m = ev_sub.add_parser("mine", help="propose fix-reversal golden cases from git history")
    m.add_argument("repo", help="path to a local clone (ours or permissively licensed)")
    m.add_argument("--out", required=True,
                   help="directory for candidate case files (keep private repos' out of git)")
    m.add_argument("--since", help="only fix commits after this date (git --since)")
    m.add_argument("--max-commits", type=int, default=2000)
    m.add_argument("--max-bug-files", type=int, default=15)
    m.add_argument("--max-bug-lines", type=int, default=600)
    m.add_argument("--max-age-days", type=int, default=365)

    doc = sub.add_parser("doctor", help="check deployment prerequisites")
    doc_sub = doc.add_subparsers(dest="doctor_cmd", required=True)
    gh = doc_sub.add_parser("github", help="check the App's permissions and events")
    gh.add_argument("--api-url", default="https://api.github.com")
    gh.add_argument("--installation-id", type=int, help="check one installation only")

    args = parser.parse_args(argv)
    configure_logging(args.log_level)
    if args.cmd == "migrate":
        _migrate()
    elif args.cmd == "api":
        _api(args.host, args.port)
    elif args.cmd == "worker":
        asyncio.run(_worker())
    elif args.cmd == "gateway":
        _gateway(args.host, args.port)
    elif args.cmd == "egress-proxy":
        _egress(args.host, args.port)
    elif args.cmd == "doctor":
        sys.exit(_doctor(args))
    elif args.eval_cmd == "mine":
        sys.exit(_mine(args))
    else:
        config = {}
        if getattr(args, "config", None):
            config = json.loads(Path(args.config).read_text())
        sys.exit(asyncio.run(_eval(args, config)))


if __name__ == "__main__":
    main()
