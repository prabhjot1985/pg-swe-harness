"""Tests that need no database."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from harness import tenant_settings
from harness.config import ModelPrice, Settings
from harness.github.app import GitHubApp, RateLimited, raise_for_rate_limit
from harness.github.webhooks import sign, verify_signature
from harness.intake import api_url_from
from harness.jobs.queue import backoff, serial_key_for
from harness.spend import Usage, month_start, next_month_start


def test_signature_current_and_previous_secret():
    body = b'{"a":1}'
    assert verify_signature(body, sign("new", body), ["new", "old"])
    assert verify_signature(body, sign("old", body), ["new", "old"])
    assert not verify_signature(body, sign("other", body), ["new", "old"])
    assert not verify_signature(body, None, ["new"])
    assert not verify_signature(body, "sha1=abc", ["new"])
    assert not verify_signature(body, sign("", body), [""])  # empty secret never matches


def test_serial_keys_and_backoff():
    assert serial_key_for("review", 1, {"repo_id": 5, "pr_number": 9}) == "review:5:9"
    assert serial_key_for("repo_backfill", 1, {"repo_id": 5}) == "code:5"
    assert serial_key_for("code_memory_update", 1, {"repo_id": 5}) == "code:5"
    assert serial_key_for("wiki_memory_update", 1, {"repo_id": 5}) == "wiki:5"
    assert serial_key_for("wiki_reembed", 3, {}) == "wiki_reembed:3"
    assert serial_key_for("task_finalize", 3, {}) is None
    assert [backoff(n).total_seconds() for n in (1, 2, 3, 4)] == [60, 300, 1800, 1800]


def test_usage_cost():
    price = ModelPrice(input=Decimal("3"), cached_input=Decimal("0.3"), output=Decimal("15"),
                       embedding=Decimal("0.02"))
    u = Usage(input_tokens=1_000_000, cached_input_tokens=500_000, output_tokens=100_000,
              embedding_tokens=1_000_000)
    # 0.5M*3 + 0.5M*0.3 + 0.1M*15 + 1M*0.02 = 1.5 + 0.15 + 1.5 + 0.02
    assert u.cost(price) == Decimal("3.170000")


def test_months():
    assert month_start(datetime(2026, 12, 10, tzinfo=UTC)).isoformat() == "2026-12-01"
    assert next_month_start(datetime(2026, 12, 31, 23, tzinfo=UTC)) == datetime(2027, 1, 1,
                                                                                tzinfo=UTC)


def test_effective_ceiling():
    s = Settings(spend_default_ceiling_usd=Decimal("10"), spend_max_ceiling_usd=Decimal("50"))
    assert tenant_settings.effective_ceiling_usd(s, {}) == Decimal("10")
    assert tenant_settings.effective_ceiling_usd(s, {"spend": {"ceiling_usd": "20"}}) == 20
    assert tenant_settings.effective_ceiling_usd(s, {"spend": {"ceiling_usd": 500}}) == 50


def test_api_url_from_installation():
    assert api_url_from({"access_tokens_url":
                         "https://ghe.corp/api/v3/app/installations/5/access_tokens"}) \
        == "https://ghe.corp/api/v3"
    assert api_url_from({}) == "https://api.github.com"


def test_rate_limit_parsing():
    now = datetime(2026, 1, 1, tzinfo=UTC)
    with pytest.raises(RateLimited) as e:
        raise_for_rate_limit(httpx.Response(429, headers={"Retry-After": "30"}), now=now)
    assert e.value.reset_at == now + timedelta(seconds=30)
    with pytest.raises(RateLimited) as e:
        raise_for_rate_limit(httpx.Response(403, headers={"X-RateLimit-Remaining": "0",
                                                          "X-RateLimit-Reset": "1767225600"}))
    assert e.value.reset_at == datetime(2026, 1, 1, tzinfo=UTC)
    raise_for_rate_limit(httpx.Response(403))  # permission error, not a rate limit
    raise_for_rate_limit(httpx.Response(200))


@pytest.fixture(scope="module")
def rsa_pem() -> tuple[str, object]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    return pem, key.public_key()


async def test_installation_token_is_cached(rsa_pem):
    pem, public = rsa_pem
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        token = request.headers["Authorization"].removeprefix("Bearer ")
        claims = jwt.decode(token, public, algorithms=["RS256"])
        assert claims["iss"] == "42"
        expires = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
        return httpx.Response(201, json={"token": f"tok{len(calls)}", "expires_at": expires})

    app = GitHubApp("42", pem, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert await app.installation_token(7, "https://api.github.com") == "tok1"
    assert await app.installation_token(7, "https://api.github.com") == "tok1"
    assert str(calls[0].url) == "https://api.github.com/app/installations/7/access_tokens"
    app.forget(7)
    assert await app.installation_token(7, "https://api.github.com") == "tok2"
    await app.aclose()


async def test_installation_token_refreshes_near_expiry(rsa_pem):
    pem, _ = rsa_pem
    n = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal n
        n += 1
        expires = (datetime.now(UTC) + timedelta(minutes=4)).isoformat()  # inside the margin
        return httpx.Response(201, json={"token": f"tok{n}", "expires_at": expires})

    app = GitHubApp("42", pem, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert await app.installation_token(7, "https://api.github.com") == "tok1"
    assert await app.installation_token(7, "https://api.github.com") == "tok2"
    await app.aclose()
