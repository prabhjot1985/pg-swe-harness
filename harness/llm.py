"""Model access for the agents: chat (Claude) and embeddings, metered call by call.

Every call is priced before it is made (an unpriced model is never called) and
its usage is written to the monthly ledger as soon as it completes (spec.md §8.1).
Agents receive a :class:`Metered` bound to one tenant; evals use one bound to
no tenant, which only accumulates totals.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol

import httpx
from psycopg_pool import AsyncConnectionPool

from harness import spend
from harness.config import Settings
from harness.spend import Usage

log = logging.getLogger(__name__)

# Models that accept the server-side refusal fallback (claude-api guidance).
_FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-fable-5-2", "claude-fable-5-1",
                    "claude-sonnet-5-5"}
_FALLBACK_BETA = "server-side-fallback-2026-07-01"


class LLMError(Exception):
    """The model returned no usable answer (refusal, truncation, invalid JSON)."""


@dataclass(frozen=True)
class ChatRequest:
    model: str
    # Stable-to-volatile system blocks; a cache breakpoint follows each non-empty one.
    system_blocks: list[str]
    user: str
    schema: dict[str, Any]
    max_tokens: int = 16_000
    effort: str = "high"


@dataclass(frozen=True)
class ChatResult:
    data: dict[str, Any]
    usage: Usage
    model: str


@dataclass(frozen=True)
class EmbedResult:
    vectors: list[list[float]]
    tokens: int


class ChatModel(Protocol):
    async def complete(self, req: ChatRequest) -> ChatResult: ...


class Embedder(Protocol):
    model: str

    async def embed(self, texts: list[str]) -> EmbedResult: ...


# ---------------------------------------------------------------------------
# Anthropic chat
# ---------------------------------------------------------------------------

class AnthropicChat:
    def __init__(self, client: Any | None = None, *, refusal_fallback: bool = True):
        if client is None:
            import anthropic

            client = anthropic.AsyncAnthropic()
        self._client = client
        self._fallback = refusal_fallback

    async def complete(self, req: ChatRequest) -> ChatResult:
        system = [
            {"type": "text", "text": block, "cache_control": {"type": "ephemeral"}}
            for block in req.system_blocks if block
        ]
        kwargs: dict[str, Any] = {
            "model": req.model,
            "max_tokens": req.max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": req.user}],
            "output_config": {"effort": req.effort,
                              "format": {"type": "json_schema", "schema": req.schema}},
        }
        if self._fallback and req.model in _FALLBACK_MODELS:
            resp = await self._client.beta.messages.create(
                betas=[_FALLBACK_BETA], fallbacks="default", **kwargs)
        else:
            resp = await self._client.messages.create(**kwargs)

        u = resp.usage
        cache_read = u.cache_read_input_tokens or 0
        cache_write = u.cache_creation_input_tokens or 0
        usage = Usage(input_tokens=u.input_tokens + cache_read + cache_write,
                      cached_input_tokens=cache_read, output_tokens=u.output_tokens)
        served_by = getattr(resp, "model", None) or req.model
        if resp.stop_reason == "refusal":
            raise LLMError("model refused the request")
        if resp.stop_reason == "max_tokens":
            raise LLMError("model output truncated at max_tokens")
        text = next((b.text for b in resp.content if b.type == "text"), "")
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise LLMError(f"model returned invalid JSON: {exc}") from None
        return ChatResult(data=data, usage=usage, model=served_by)


# ---------------------------------------------------------------------------
# Embeddings (OpenAI-compatible /v1/embeddings)
# ---------------------------------------------------------------------------

class HttpEmbedder:
    def __init__(self, *, model: str, api_url: str, api_key: str, dimension: int,
                 client: httpx.AsyncClient | None = None):
        self.model = model
        self._url = api_url.rstrip("/") + "/embeddings"
        self._key = api_key
        self._dimension = dimension
        self._client = client or httpx.AsyncClient(timeout=30)

    async def embed(self, texts: list[str]) -> EmbedResult:
        if not texts:
            return EmbedResult([], 0)
        resp = await self._client.post(
            self._url, headers={"Authorization": f"Bearer {self._key}"},
            json={"model": self.model, "input": texts, "dimensions": self._dimension})
        resp.raise_for_status()
        body = resp.json()
        rows = sorted(body["data"], key=lambda r: r["index"])
        vectors = [r["embedding"] for r in rows]
        if any(len(v) != self._dimension for v in vectors):
            raise LLMError("embedding dimension does not match embedding.dimension")
        return EmbedResult(vectors, int((body.get("usage") or {}).get("total_tokens", 0)))


def build_models(settings: Settings) -> tuple[ChatModel, Embedder]:
    key = ""
    if settings.embedding_api_key_path:
        key = Path(settings.embedding_api_key_path).read_text().strip()
    embedder = HttpEmbedder(model=settings.embedding_model, api_url=settings.embedding_api_url,
                            api_key=key, dimension=settings.embedding_dimension)
    return AnthropicChat(), embedder


# ---------------------------------------------------------------------------
# Metering
# ---------------------------------------------------------------------------

@dataclass
class Totals:
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    embedding_tokens: int = 0
    cost_usd: Decimal = Decimal(0)

    def add(self, usage: Usage, cost: Decimal) -> None:
        self.input_tokens += usage.input_tokens
        self.cached_input_tokens += usage.cached_input_tokens
        self.output_tokens += usage.output_tokens
        self.embedding_tokens += usage.embedding_tokens
        self.cost_usd += cost

    def as_json(self) -> dict[str, Any]:
        return {"input": self.input_tokens, "cached_input": self.cached_input_tokens,
                "output": self.output_tokens, "embedding": self.embedding_tokens}


@dataclass
class Metered:
    """Chat and embedding access for one tenant (or none, for offline evals)."""

    settings: Settings
    chat_model: ChatModel
    embedder: Embedder
    pool: AsyncConnectionPool | None = None
    installation_id: int | None = None
    totals: Totals = field(default_factory=Totals)

    def fork(self) -> Metered:
        """Same tenant and models, fresh totals (one per agent stage)."""
        return Metered(self.settings, self.chat_model, self.embedder, self.pool,
                       self.installation_id)

    async def _record(self, model: str, usage: Usage) -> None:
        price = spend.price_for(self.settings, model) if model in self.settings.pricing \
            else None
        cost = usage.cost(price) if price else Decimal(0)
        self.totals.add(usage, cost)
        if self.pool is not None and self.installation_id is not None:
            await spend.record_usage(self.pool, self.settings,
                                     installation_id=self.installation_id, model=model,
                                     usage=usage)

    async def chat(self, req: ChatRequest) -> dict[str, Any]:
        spend.price_for(self.settings, req.model)  # never call an unpriced model
        result = await self.chat_model.complete(req)
        await self._record(result.model if result.model in self.settings.pricing
                           else req.model, result.usage)
        return result.data

    async def embed(self, texts: list[str]) -> list[list[float]]:
        spend.price_for(self.settings, self.embedder.model)
        result = await self.embedder.embed(texts)
        await self._record(self.embedder.model, Usage(embedding_tokens=result.tokens))
        return result.vectors


def vector_literal(vec: list[float]) -> str:
    """pgvector text form; passed as a parameter and cast with ``::vector``."""
    return "[" + ",".join(f"{x:.7g}" for x in vec) + "]"
