"""Encrypted BYOK provider key storage (M3 Tenant Portal)."""

from __future__ import annotations

import hashlib
import os
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from harness.config import Settings

PROVIDERS = ("anthropic", "gemini", "openai")


def _aad(installation_id: int, provider: str) -> bytes:
    return f"install:{installation_id}:provider:{provider}".encode()


def derive_key(settings: Settings) -> bytes:
    """Derive a 256-bit AES-GCM key from the highest-priority configured secret."""
    for candidate in (settings.secrets_key, settings.session_secret, settings.admin_token):
        raw = candidate.get_secret_value()
        if raw:
            return hashlib.sha256(raw.encode("utf-8")).digest()
    raise RuntimeError(
        "secret encryption requires HARNESS_SECRETS_KEY, HARNESS_SESSION_SECRET, "
        "or HARNESS_ADMIN_TOKEN"
    )


def encrypt_secret(settings: Settings, plaintext: str, *, aad: bytes) -> bytes:
    key = derive_key(settings)
    nonce = os.urandom(12)
    ct = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), aad)
    return nonce + ct


def decrypt_secret(settings: Settings, blob: bytes, *, aad: bytes) -> str:
    if len(blob) < 13:
        raise ValueError("invalid ciphertext blob")
    key = derive_key(settings)
    nonce, ct = blob[:12], blob[12:]
    return AESGCM(key).decrypt(nonce, ct, aad).decode("utf-8")


def key_hint(plaintext: str) -> str:
    stripped = plaintext.strip()
    return f"••••{stripped[-4:]}" if len(stripped) >= 8 else "••••"


async def list_provider_keys(conn, installation_id: int) -> list[dict[str, Any]]:
    cur = await conn.execute(
        "SELECT provider, key_hint, updated_by, updated_at"
        " FROM installation_secrets WHERE installation_id = %s",
        (installation_id,),
    )
    rows = {r["provider"]: r for r in await cur.fetchall()}
    out = []
    for p in PROVIDERS:
        row = rows.get(p)
        out.append({
            "provider": p,
            "configured": row is not None,
            "hint": row["key_hint"] if row else None,
            "updated_by": row["updated_by"] if row else None,
            "updated_at": row["updated_at"] if row else None,
        })
    return out


async def set_provider_key(conn, settings: Settings, installation_id: int, provider: str,
                           api_key: str, actor: str) -> dict[str, Any]:
    if provider not in PROVIDERS:
        raise ValueError(f"unsupported provider: {provider}")
    cleaned = api_key.strip()
    if not cleaned:
        raise ValueError("api_key must not be empty")
    blob = encrypt_secret(settings, cleaned, aad=_aad(installation_id, provider))
    hint = key_hint(cleaned)
    cur = await conn.execute(
        """
        INSERT INTO installation_secrets (installation_id, provider, key_ciphertext, key_hint,
                                          updated_by, updated_at)
        VALUES (%s, %s, %s, %s, %s, now())
        ON CONFLICT (installation_id, provider) DO UPDATE SET
            key_ciphertext = EXCLUDED.key_ciphertext,
            key_hint = EXCLUDED.key_hint,
            updated_by = EXCLUDED.updated_by,
            updated_at = now()
        RETURNING provider, key_hint, updated_by, updated_at
        """,
        (installation_id, provider, blob, hint, actor),
    )
    row = await cur.fetchone()
    return {
        "provider": row["provider"],
        "configured": True,
        "hint": row["key_hint"],
        "updated_by": row["updated_by"],
        "updated_at": row["updated_at"],
    }


async def delete_provider_key(conn, installation_id: int, provider: str) -> bool:
    if provider not in PROVIDERS:
        raise ValueError(f"unsupported provider: {provider}")
    cur = await conn.execute(
        "DELETE FROM installation_secrets WHERE installation_id = %s AND provider = %s",
        (installation_id, provider),
    )
    return cur.rowcount > 0


async def get_provider_key(conn, settings: Settings, installation_id: int,
                           provider: str) -> str | None:
    """Return the decrypted BYOK key if configured, else ``None``.

    Does not require a configured encryption key unless a stored secret row exists.
    """
    if provider not in PROVIDERS:
        return None
    cur = await conn.execute(
        "SELECT key_ciphertext FROM installation_secrets"
        " WHERE installation_id = %s AND provider = %s",
        (installation_id, provider),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    return decrypt_secret(settings, bytes(row["key_ciphertext"]),
                          aad=_aad(installation_id, provider))
