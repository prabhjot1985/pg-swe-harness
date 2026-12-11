"""Webhook signature verification (spec.md §4.1 step 1)."""

from __future__ import annotations

import hashlib
import hmac


def sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def verify_signature(body: bytes, header: str | None, secrets: list[str]) -> bool:
    """Check ``X-Hub-Signature-256`` against every configured secret.

    Every candidate is compared in constant time, and all are always checked, so
    timing does not reveal which secret matched.
    """
    if not header or not header.startswith("sha256="):
        return False
    ok = False
    for secret in secrets:
        if secret:
            ok |= hmac.compare_digest(sign(secret, body), header)
    return ok
