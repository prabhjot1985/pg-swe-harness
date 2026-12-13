# LLM Abstraction, Spend Ledger & Config

Provider-agnostic chat/embedding wrappers ([harness/llm.py](../../harness/llm.py)), monthly USD metering ([harness/spend.py](../../harness/spend.py)), deployment settings ([harness/config.py](../../harness/config.py)), per-tenant overrides ([harness/tenant_settings.py](../../harness/tenant_settings.py)), and CLI ([harness/cli.py](../../harness/cli.py)).

## LLM backends (`harness/llm.py`)

```
Agent / Eval ──► Metered(settings, chat_model, embedder, pool, installation_id)
                   ├── chat(ChatRequest):
                   │     1. spend.price_for(settings, req.model)  (fail-closed if unpriced)
                   │     2. RoutingChat -> AnthropicChat, GeminiChat, or OpenAIChat
                   │     3. spend.record_usage() -> installation_usage_monthly
                   └── embed(texts):
                         1. spend.price_for(settings, embedder.model)
                         2. HttpEmbedder (/v1/embeddings) or GeminiEmbedder (:batchEmbedContents)
                         3. spend.record_usage() -> installation_usage_monthly
```

- **`AnthropicChat`:** Sends `system_blocks` with ephemeral `cache_control` breakpoints, structured JSON schema `output_config`, `effort`, and optional server-side refusal fallback (`_FALLBACK_BETA`).
- **`GeminiChat`:** Calls `POST /v1beta/models/{model}:generateContent` with `x-goog-api-key`, `systemInstruction`, `responseJsonSchema`, skips `"thought": true` parts before `json.loads`, and accounts for `promptTokenCount`, `cachedContentTokenCount`, and `candidatesTokenCount + thoughtsTokenCount`.
- **`OpenAIChat`:** Calls the OpenAI Responses API (`POST /v1/responses`) with `Authorization: Bearer`, `instructions`, `reasoning.effort`, and `text.format` (`json_schema`, `strict: true`) for Codex models (`gpt-5.3-codex`, `gpt-5.2-codex`, `gpt-5.1-codex`, `gpt-5.1-codex-max`, `gpt-5.1-codex-mini`, `gpt-5-codex`, `codex-mini-latest`), accounting for `input_tokens`, `cached_tokens`, `output_tokens`, and `reasoning_tokens`.
- **`GeminiEmbedder`:** Calls `:batchEmbedContents` in chunks of `100` with `outputDimensionality = settings.embedding_dimension` (`1536`) so `gemini-embedding-001` shares the exact `vector(1536)` schema used by OpenAI embeddings.
- **`RoutingChat`:** Lazily instantiates Anthropic, Gemini, or OpenAI backends per call based on `gemini*` / `claude*` / `gpt-*` / `*codex*` / `o1*` / `o3*` / `o4*` model prefix or `settings.llm_provider`.

## Spend ledger & ceilings (`harness/spend.py`)

- Every model/embedding call immediately commits tokens and quantized USD cost (`cost = (uncached * input + cached * cached_input + output * output + embedding * embedding) / 1_000_000`) into `installation_usage_monthly` (`ON CONFLICT DO UPDATE`). Usage is never rolled back if a job later fails.
- **`spend_status()`** compares `spend_usd` against `effective_ceiling_usd = min(tenant spend.ceiling_usd or spend_default_ceiling_usd, spend_max_ceiling_usd)`:
  - Reviews over ceiling skip with `error = 'spend_ceiling'` and post at most one notice per month (`claim_ceiling_notice`).
  - Memory/backfill/re-embed jobs defer to `next_month_start()`.
  - Task sandboxes are hard-capped mid-run by `Gateway`.

## Configuration & CLI (`config.py`, `tenant_settings.py`, `cli.py`)

- **`Settings` (`HARNESS_*`):**
  - `env_ignore_empty=True` and `_drop_blank_overrides` ignore empty strings (`""`) passed by Docker Compose `${VAR:-}`.
  - `HARNESS_PRICING` partial JSON overrides merge onto `default_pricing()` so calibrating a single model never drops built-in defaults.
  - `_apply_provider_defaults` switches unset `review_model`, `summary_model`, `agent_runner`, `agent_model`, and `embedding_model` to workload-split Gemini (`gemini-4-neon` review / `gemini-4-hydrogen` runner / `gemini-3.5-flash-lite` summary) or OpenAI Codex (`gpt-5.3-codex` review / `gpt-5.1-codex-mini` runner & summary) defaults when `HARNESS_LLM_PROVIDER` is `gemini` or `openai`, while preserving explicit overrides (such as `gemini-3.8-flash` / `gemini-4-hydrogen` or `gpt-5.1-codex-max`).
- **`tenant_settings.py`:** Resolves `AgentSettings` and `TaskSettings`, capping tenant-supplied budgets, token limits, file/line limits, and sandbox sizes so overrides can only tighten deployment defaults.
- **`harness` CLI (`cli.py`):** Exposes `migrate`, `api`, `worker`, `gateway`, `egress-proxy`, `doctor github`, and `eval {run,gate,promote,tasks,mine}`.
