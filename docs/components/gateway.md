# LLM Gateway (`harness gateway`)

Metered reverse proxy ([harness/gateway/app.py](../../harness/gateway/app.py)) listening on `:8090` inside the `harness-sandbox` network. Keeps real provider keys out of sandboxes while enforcing per-run and per-tenant spend limits.

## Data flow

```
Sandbox CLI (ANTHROPIC_BASE_URL / OPENAI_BASE_URL / GOOGLE_GEMINI_BASE_URL)
  │  run token in `x-api-key`, `x-goog-api-key`, `Authorization: Bearer`, or `?key=`
  ▼
Gateway.forward()
  ├── 1. admit(token): sha256(token) -> task_runs + spend_status()
  │       └─ rejects inactive/expired runs or exhausted budget (marks failure_reason='budget_exceeded')
  ├── 2. cap_output(run, model, requested): looks up pricing[model] + agent_model_allowlist
  │       └─ caps `max_tokens` / `max_output_tokens` / `max_completion_tokens` / `generationConfig.maxOutputTokens`
  ├── 3. Strip run token, inject real provider key, preserve query params (e.g. `?alt=sse`)
  ├── 4. Forward non-streaming or SSE streaming request upstream
  └── 5. meter(): record_usage() -> installation_usage_monthly, task_runs.cost_usd, tasks.spend_usd
```

## Important code pieces

- **Routes (`create_gateway`):**
  - **Anthropic:** `POST /anthropic/v1/messages` (metered), `POST /anthropic/v1/messages/count_tokens`, `GET /anthropic/v1/models`.
  - **OpenAI:** `POST /openai/v1/responses`, `POST /openai/v1/chat/completions` (forces `stream_options.include_usage = true` when streaming), `GET /openai/v1/models` (unmetered); meters both `response.completed` and `response.incomplete` SSE events.
  - **Gemini:** `POST /gemini/v1beta/models/{model}:generateContent` (metered), `:streamGenerateContent` (metered SSE), `:countTokens` (unmetered), `GET /gemini/v1beta/models*`. `_parse_gemini_action` rejects unknown actions or path traversal (`/` / `..`).
- **Admission & budget capping (`Gateway.admit`, `Gateway.cap_output`):**
  - `remaining = min(run.budget_usd - run.cost_usd, tenant_ceiling_usd - tenant_spend_usd)`.
  - `cap_output` computes `int(remaining * 1_000_000 / price.output)` so an in-flight call can overshoot by at most its input cost.
  - Rejects unpriced models or models outside `agent_model_allowlist` with `400`.
- **Streaming & usage parsing (`_relay`, `_collect_usage`, `_priced_model`):**
  - `_relay` yields raw SSE chunks to the sandbox immediately while line-buffering `data:` JSON events to accumulate `usage` / `usageMetadata` and meter in `finally:`.
  - `_priced_model` resolves upstream snapshot names (such as `gemini-2.5-pro-001`) back to the requested priced model name if the snapshot is not explicitly listed in `settings.pricing`.
  - `usage_anthropic`, `usage_openai`, and `usage_gemini` normalize cached tokens (`cache_read_input_tokens`, `cached_tokens`, `cachedContentTokenCount`) and Gemini thinking tokens (`thoughtsTokenCount`).
