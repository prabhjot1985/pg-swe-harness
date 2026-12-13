"""Model access for the agents: chat (Claude, Gemini, OpenAI/Codex) and embeddings.

Every call is priced before it is made (an unpriced model is never called) and
its usage is written to the monthly ledger as soon as it completes (spec.md §8.1).
Agents receive a :class:`Metered` bound to one tenant; evals use one bound to
no tenant, which only accumulates totals.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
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


_GEMINI_REFUSAL_REASONS = frozenset({
    "SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII",
})
_GEMINI_BATCH_LIMIT = 100


def _read_key(path: str | None, env: str) -> str:
    if path:
        p = Path(path)
        if p.is_file():
            val = p.read_text().strip()
            if val:
                return val
    return os.environ.get(env, "")


_GEMINI_EFFORT_BUDGET = {"low": 1024, "medium": 4096, "high": 8192}


class GeminiChat:
    """Google Gemini chat backend via ``generateContent`` REST API."""

    def __init__(self, *, api_key: str,
                 api_url: str = "https://generativelanguage.googleapis.com",
                 client: httpx.AsyncClient | None = None):
        self._key = api_key
        self._url = api_url.rstrip("/")
        self._client = client or httpx.AsyncClient(timeout=120)

    async def complete(self, req: ChatRequest) -> ChatResult:
        if not self._key:
            raise LLMError("GEMINI_API_KEY is not configured")
        effort_budget = _GEMINI_EFFORT_BUDGET.get(req.effort, 4096)
        thinking_budget = min(effort_budget, max(256, req.max_tokens // 2))
        payload: dict[str, Any] = {
            "contents": [{"role": "user", "parts": [{"text": req.user}]}],
            "generationConfig": {
                "maxOutputTokens": req.max_tokens,
                "temperature": 0,
                "responseMimeType": "application/json",
                "responseJsonSchema": req.schema,
                "thinkingConfig": {"thinkingBudget": thinking_budget},
            },
        }
        system_parts = [{"text": block} for block in req.system_blocks if block]
        if system_parts:
            payload["systemInstruction"] = {"parts": system_parts}

        resp = await self._client.post(
            f"{self._url}/v1beta/models/{req.model}:generateContent",
            headers={"x-goog-api-key": self._key},
            json=payload,
        )
        resp.raise_for_status()
        body = resp.json()

        prompt_feedback = body.get("promptFeedback") or {}
        if prompt_feedback.get("blockReason"):
            raise LLMError("model refused the request")
        candidates = body.get("candidates") or []
        if not candidates:
            raise LLMError("model returned no candidates")
        cand = candidates[0]
        finish = cand.get("finishReason")
        if finish in _GEMINI_REFUSAL_REASONS:
            raise LLMError("model refused the request")
        u = body.get("usageMetadata") or {}
        if finish == "MAX_TOKENS":
            cand_t = int(u.get("candidatesTokenCount") or 0)
            thought_t = int(u.get("thoughtsTokenCount") or 0)
            raise LLMError(
                f"model output truncated at max_tokens "
                f"(candidates={cand_t}, thoughts={thought_t})"
            )

        parts = (cand.get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise LLMError(f"model returned invalid JSON: {exc}") from None

        prompt_tokens = int(u.get("promptTokenCount") or 0)
        cached_tokens = int(u.get("cachedContentTokenCount") or 0)
        thought_tokens = int(u.get("thoughtsTokenCount") or 0)
        output_tokens = int(u.get("candidatesTokenCount") or 0) + thought_tokens
        usage = Usage(
            input_tokens=prompt_tokens,
            cached_input_tokens=cached_tokens,
            output_tokens=output_tokens,
            thinking_tokens=thought_tokens,
        )
        served_by = body.get("modelVersion") or req.model
        return ChatResult(data=data, usage=usage, model=served_by)


_OPENAI_REASONING_EFFORT = frozenset({"low", "medium", "high"})


class OpenAIChat:
    """OpenAI chat backend via the Responses API (required for Codex models)."""

    def __init__(self, *, api_key: str,
                 api_url: str = "https://api.openai.com/v1",
                 client: httpx.AsyncClient | None = None):
        self._key = api_key
        self._url = api_url.rstrip("/")
        self._client = client or httpx.AsyncClient(timeout=120)

    async def complete(self, req: ChatRequest) -> ChatResult:
        if not self._key:
            raise LLMError("OPENAI_API_KEY is not configured")
        effort = req.effort if req.effort in _OPENAI_REASONING_EFFORT else "medium"
        payload: dict[str, Any] = {
            "model": req.model,
            "input": req.user,
            "max_output_tokens": req.max_tokens,
            "reasoning": {"effort": effort},
        }
        instructions = "\n\n".join(block for block in req.system_blocks if block)
        if instructions:
            payload["instructions"] = instructions
        if req.schema:
            payload["text"] = {
                "format": {
                    "type": "json_schema",
                    "name": "harness_output",
                    "strict": True,
                    "schema": req.schema,
                }
            }

        resp = await self._client.post(
            f"{self._url}/responses",
            headers={"Authorization": f"Bearer {self._key}"},
            json=payload,
        )
        resp.raise_for_status()
        body = resp.json()

        status = body.get("status")
        if status == "failed":
            raise LLMError(f"model request failed: {body.get('error')}")
        if status == "incomplete":
            reason = (body.get("incomplete_details") or {}).get("reason")
            if reason == "max_output_tokens":
                raise LLMError("model output truncated at max_tokens")
            if reason == "content_filter":
                raise LLMError("model refused the request")
            raise LLMError(f"model response incomplete: {reason}")

        chunks: list[str] = []
        for item in body.get("output") or []:
            if item.get("type") != "message":
                continue
            for part in item.get("content") or []:
                ptype = part.get("type")
                if ptype == "refusal":
                    raise LLMError("model refused the request")
                if ptype == "output_text":
                    chunks.append(part.get("text", ""))
        text = "".join(chunks)
        if not text and isinstance(body.get("output_text"), str):
            text = body["output_text"]

        try:
            data = json.loads(text)
        except ValueError as exc:
            raise LLMError(f"model returned invalid JSON: {exc}") from None

        u = body.get("usage") or {}
        inp = int(u.get("input_tokens") or 0)
        cached = int((u.get("input_tokens_details") or {}).get("cached_tokens") or 0)
        out = int(u.get("output_tokens") or 0)
        thinking = int((u.get("output_tokens_details") or {}).get("reasoning_tokens") or 0)
        usage = Usage(
            input_tokens=inp,
            cached_input_tokens=cached,
            output_tokens=out,
            thinking_tokens=thinking,
        )
        served_by = body.get("model") or req.model
        return ChatResult(data=data, usage=usage, model=served_by)


# ---------------------------------------------------------------------------
# Embeddings (OpenAI-compatible /v1/embeddings and Gemini batchEmbedContents)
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


class GeminiEmbedder:
    """Google Gemini embeddings via ``batchEmbedContents`` with ``outputDimensionality``."""

    def __init__(self, *, model: str, api_url: str, api_key: str, dimension: int,
                 client: httpx.AsyncClient | None = None):
        self.model = model
        self._url = f"{api_url.rstrip('/')}/v1beta/models/{model}:batchEmbedContents"
        self._key = api_key
        self._dimension = dimension
        self._client = client or httpx.AsyncClient(timeout=30)

    async def embed(self, texts: list[str]) -> EmbedResult:
        if not texts:
            return EmbedResult([], 0)
        if not self._key:
            raise LLMError("GEMINI_API_KEY is not configured")
        vectors: list[list[float]] = []
        total_tokens = 0
        for i in range(0, len(texts), _GEMINI_BATCH_LIMIT):
            chunk = texts[i : i + _GEMINI_BATCH_LIMIT]
            requests = [
                {
                    "model": f"models/{self.model}",
                    "content": {"parts": [{"text": t}]},
                    "outputDimensionality": self._dimension,
                }
                for t in chunk
            ]
            resp = await self._client.post(
                self._url, headers={"x-goog-api-key": self._key},
                json={"requests": requests},
            )
            resp.raise_for_status()
            body = resp.json()
            chunk_vecs = [e["values"] for e in body["embeddings"]]
            if len(chunk_vecs) != len(chunk) or any(
                len(v) != self._dimension for v in chunk_vecs
            ):
                raise LLMError("embedding dimension does not match embedding.dimension")
            vectors.extend(chunk_vecs)
            meta_tokens = (body.get("usageMetadata") or {}).get("totalTokenCount")
            if meta_tokens is not None:
                total_tokens += int(meta_tokens)
            else:
                total_tokens += max(1, sum(len(t) for t in chunk) // 4)
        return EmbedResult(vectors, total_tokens)


class RoutingChat:
    """Route chat calls to Anthropic, Gemini, or OpenAI based on model prefix or default."""

    def __init__(self, *, default_provider: str,
                 anthropic_factory: Callable[[], ChatModel],
                 gemini_factory: Callable[[], ChatModel],
                 openai_factory: Callable[[], ChatModel] | None = None):
        self._default = default_provider
        self._factories: dict[str, Callable[[], ChatModel]] = {
            "anthropic": anthropic_factory,
            "gemini": gemini_factory,
        }
        if openai_factory is not None:
            self._factories["openai"] = openai_factory
        self._backends: dict[str, ChatModel] = {}

    def _backend_for(self, model: str) -> ChatModel:
        if model.startswith("gemini"):
            provider = "gemini"
        elif model.startswith("claude"):
            provider = "anthropic"
        elif "openai" in self._factories and (
            model.startswith(("gpt-", "codex", "o1", "o3", "o4")) or "codex" in model
        ):
            provider = "openai"
        else:
            provider = self._default
        if provider not in self._backends:
            self._backends[provider] = self._factories[provider]()
        return self._backends[provider]

    async def complete(self, req: ChatRequest) -> ChatResult:
        return await self._backend_for(req.model).complete(req)


def build_models(settings: Settings) -> tuple[ChatModel, Embedder]:
    gemini_key = _read_key(settings.gemini_api_key_path, "GEMINI_API_KEY")
    openai_key = _read_key(settings.openai_api_key_path, "OPENAI_API_KEY")
    chat = RoutingChat(
        default_provider=settings.llm_provider,
        anthropic_factory=AnthropicChat,
        gemini_factory=lambda: GeminiChat(api_key=gemini_key, api_url=settings.gemini_api_url),
        openai_factory=lambda: OpenAIChat(api_key=openai_key, api_url=settings.openai_api_url),
    )
    if settings.effective_embedding_provider == "gemini":
        emb_key = gemini_key or _read_key(settings.embedding_api_key_path, "GEMINI_API_KEY")
        embedder: Embedder = GeminiEmbedder(
            model=settings.embedding_model, api_url=settings.gemini_api_url,
            api_key=emb_key, dimension=settings.embedding_dimension,
        )
    else:
        key = _read_key(settings.embedding_api_key_path, "OPENAI_API_KEY") or openai_key
        embedder = HttpEmbedder(
            model=settings.embedding_model, api_url=settings.embedding_api_url,
            api_key=key, dimension=settings.embedding_dimension,
        )
    return chat, embedder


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
