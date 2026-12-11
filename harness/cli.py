"""Command line entry point: ``harness migrate | api | worker | eval``."""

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
    conn = await _connect(settings)
    async with conn:
        if args.eval_cmd == "gate":
            cand = await runner.load_runs(conn, candidate_id=args.candidate)
            if not cand:
                print(f"no runs for candidate {args.candidate}", file=sys.stderr)
                return 2
            failures = runner.gate(cand, await runner.load_runs(conn, baseline=True), settings)
            for f in failures:
                print(f"FAIL {f}")
            print("PASS (needs maintainer sign-off: harness eval promote)" if not failures
                  else "GATE FAILED")
            return 1 if failures else 0
        n = await runner.promote(conn, args.candidate)
        print(f"marked {n} runs of {args.candidate} as baseline")
        return 0 if n else 2


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="harness")
    parser.add_argument("--log-level", default="INFO")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate", help="apply database migrations")
    api = sub.add_parser("api", help="run the API server")
    api.add_argument("--host", default="0.0.0.0")
    api.add_argument("--port", type=int, default=8080)
    sub.add_parser("worker", help="run a worker")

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
    p = ev_sub.add_parser("promote", help="mark a candidate's runs as the baseline")
    p.add_argument("--candidate", required=True)

    args = parser.parse_args(argv)
    configure_logging(args.log_level)
    if args.cmd == "migrate":
        _migrate()
    elif args.cmd == "api":
        _api(args.host, args.port)
    elif args.cmd == "worker":
        asyncio.run(_worker())
    else:
        config = {}
        if getattr(args, "config", None):
            config = json.loads(Path(args.config).read_text())
        sys.exit(asyncio.run(_eval(args, config)))


if __name__ == "__main__":
    main()
