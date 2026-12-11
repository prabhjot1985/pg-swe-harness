"""Connection pools (spec.md §7).

The API and the workers use separate pools so worker bursts cannot slow
webhook intake. Worker connections run with a statement timeout.
"""

from __future__ import annotations

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from harness.config import Settings


def _pool(dsn: str, *, name: str, options: str | None, min_size: int, max_size: int
          ) -> AsyncConnectionPool:
    kwargs: dict = {"row_factory": dict_row, "application_name": f"harness-{name}"}
    if options:
        kwargs["options"] = options
    return AsyncConnectionPool(
        dsn, kwargs=kwargs, min_size=min_size, max_size=max_size, name=name, open=False
    )


def api_pool(settings: Settings) -> AsyncConnectionPool:
    return _pool(settings.database_url, name="api", options=None, min_size=1, max_size=10)


def worker_pool(settings: Settings) -> AsyncConnectionPool:
    return _pool(
        settings.database_url,
        name="worker",
        options=f"-c statement_timeout={settings.worker_statement_timeout_ms}",
        min_size=1,
        # One connection per concurrent job, plus heartbeats and maintenance loops.
        max_size=settings.worker_concurrency * 2 + 2,
    )
