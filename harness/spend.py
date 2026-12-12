"""Spend ledger and per-tenant ceilings (spec.md §8)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from harness import tenant_settings
from harness.config import ModelPrice, Settings

log = logging.getLogger(__name__)

_MILLION = Decimal(1_000_000)


class UnpricedModel(Exception):  # noqa: N818
    """No ``pricing.<model>`` entry: the call cannot be metered, so it must not be made."""


def month_start(now: datetime | None = None) -> date:
    now = now or datetime.now(UTC)
    return date(now.year, now.month, 1)


def next_month_start(now: datetime | None = None) -> datetime:
    now = now or datetime.now(UTC)
    year, month = (now.year + 1, 1) if now.month == 12 else (now.year, now.month + 1)
    return datetime(year, month, 1, tzinfo=UTC)


def price_for(settings: Settings, model: str) -> ModelPrice:
    """Look up a model's price. Agents call this before a model call (§8.1)."""
    try:
        return settings.pricing[model]
    except KeyError:
        raise UnpricedModel(model) from None


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    cached_input_tokens: int = 0  # subset of input_tokens served from the prompt cache
    output_tokens: int = 0
    embedding_tokens: int = 0
    thinking_tokens: int = 0

    def cost(self, price: ModelPrice) -> Decimal:
        uncached = max(self.input_tokens - self.cached_input_tokens, 0)
        total = (
            uncached * price.input
            + self.cached_input_tokens * price.cached_input
            + self.output_tokens * price.output
            + self.embedding_tokens * price.embedding
        ) / _MILLION
        return total.quantize(Decimal("0.000001"))


async def record_usage(pool: AsyncConnectionPool, settings: Settings, *, installation_id: int,
                       model: str, usage: Usage, now: datetime | None = None) -> Decimal:
    """Add one call's usage to the monthly ledger in its own short transaction.

    Never fenced or rolled back with the job: the money is spent either way.
    """
    try:
        cost = usage.cost(price_for(settings, model))
    except UnpricedModel:
        # The call already happened; record its tokens and make the gap loud.
        log.error("usage for unpriced model", extra={"model": model,
                                                     "installation_id": installation_id})
        cost = Decimal(0)
    async with pool.connection() as conn, conn.transaction():
        await conn.execute(
            """
            INSERT INTO installation_usage_monthly AS u
                (installation_id, month, input_tokens, cached_input_tokens,
                 output_tokens, embedding_tokens, spend_usd)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (installation_id, month) DO UPDATE SET
                input_tokens = u.input_tokens + EXCLUDED.input_tokens,
                cached_input_tokens = u.cached_input_tokens + EXCLUDED.cached_input_tokens,
                output_tokens = u.output_tokens + EXCLUDED.output_tokens,
                embedding_tokens = u.embedding_tokens + EXCLUDED.embedding_tokens,
                spend_usd = u.spend_usd + EXCLUDED.spend_usd
            """,
            (installation_id, month_start(now), usage.input_tokens, usage.cached_input_tokens,
             usage.output_tokens, usage.embedding_tokens, cost),
        )
    return cost


@dataclass(frozen=True)
class SpendStatus:
    spend_usd: Decimal
    ceiling_usd: Decimal

    @property
    def over_ceiling(self) -> bool:
        return self.spend_usd >= self.ceiling_usd


async def spend_status(conn: AsyncConnection, settings: Settings, installation_id: int,
                       now: datetime | None = None) -> SpendStatus:
    cur = await conn.execute(
        """
        SELECT i.settings, COALESCE(u.spend_usd, 0) AS spend_usd
        FROM installations i
        LEFT JOIN installation_usage_monthly u
               ON u.installation_id = i.id AND u.month = %s
        WHERE i.id = %s
        """,
        (month_start(now), installation_id),
    )
    row = await cur.fetchone()
    if row is None:
        raise LookupError(f"installation {installation_id} not found")
    return SpendStatus(
        spend_usd=Decimal(row["spend_usd"]),
        ceiling_usd=tenant_settings.effective_ceiling_usd(settings, row["settings"]),
    )


async def claim_ceiling_notice(conn: AsyncConnection, installation_id: int,
                               now: datetime | None = None) -> bool:
    """Return True for exactly one caller per tenant and month (§8.2 notice guard)."""
    cur = await conn.execute(
        """
        INSERT INTO installation_usage_monthly AS u (installation_id, month, ceiling_notified_at)
        VALUES (%s, %s, now())
        ON CONFLICT (installation_id, month) DO UPDATE SET ceiling_notified_at = now()
            WHERE u.ceiling_notified_at IS NULL
        RETURNING 1
        """,
        (installation_id, month_start(now)),
    )
    return await cur.fetchone() is not None
