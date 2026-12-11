"""Command line entry point: ``harness migrate | api | worker``."""

from __future__ import annotations

import argparse
import asyncio
import signal

from harness.config import get_settings
from harness.log import configure_logging


def _migrate() -> None:
    from harness.db.migrate import migrate

    migrate(get_settings().database_url)


def _api(host: str, port: int) -> None:
    import uvicorn

    from harness.api.app import create_app

    uvicorn.run(create_app(), host=host, port=port, log_config=None, access_log=False)


async def _worker() -> None:
    from harness.db.pool import worker_pool
    from harness.worker import Worker

    settings = get_settings()
    pool = worker_pool(settings)
    await pool.open()
    worker = Worker(pool, settings)
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, worker.stop)
    try:
        await worker.run()
    finally:
        await pool.close()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="harness")
    parser.add_argument("--log-level", default="INFO")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate", help="apply database migrations")
    api = sub.add_parser("api", help="run the API server")
    api.add_argument("--host", default="0.0.0.0")
    api.add_argument("--port", type=int, default=8080)
    sub.add_parser("worker", help="run a worker")
    args = parser.parse_args(argv)

    configure_logging(args.log_level)
    if args.cmd == "migrate":
        _migrate()
    elif args.cmd == "api":
        _api(args.host, args.port)
    else:
        asyncio.run(_worker())


if __name__ == "__main__":
    main()
