"""Control-flow exceptions a job handler may raise (spec.md §5.4)."""

from __future__ import annotations

from datetime import datetime


class Defer(Exception):  # noqa: N818
    """Return the job to pending until ``run_at`` without consuming an attempt."""

    def __init__(self, run_at: datetime, reason: str):
        super().__init__(reason)
        self.run_at = run_at
        self.reason = reason
