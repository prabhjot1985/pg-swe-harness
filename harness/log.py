"""Structured JSON logging and audit events (spec.md §7, §10).

Logs carry metadata only: never source code, diffs, issue text or webhook bodies.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any

_RESERVED = set(vars(logging.makeLogRecord({})).keys()) | {"message", "asctime"}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key, value in vars(record).items():
            if key not in _RESERVED and not key.startswith("_"):
                out[key] = value
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out, default=str)


def configure_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)


_audit = logging.getLogger("harness.audit")


def audit(action: str, *, actor: str, installation_id: int | None = None,
          request_id: str | None = None, **extra: Any) -> None:
    """Emit one audit event (spec.md §7)."""
    _audit.info(
        action,
        extra={
            "audit": True,
            "action": action,
            "actor": actor,
            "installation_id": installation_id,
            "request_id": request_id,
            **extra,
        },
    )
