# pg-swe-harness

An enterprise-grade, multi-tenant, self-hosted **PostgreSQL + `pgvector` Software Engineering (SWE) Agent Harness** uniting codebase memory, tribal wiki lore, and automated PR review.

> **Status:** Architecture & Functional Specifications (`v1` design complete; implementation upcoming).

---

## Why pg-swe-harness?

Most AI engineering tools either act as stateless diff wrappers (missing repo conventions and architectural context) or sprawl across separate queues, caches, and vector databases.

**pg-swe-harness** separates reasoning into **three specialized agents** coordinated over **one PostgreSQL + `pgvector` database**:

1. **Code Agent** (`code-agent/`) — Sandboxed git diffing, noise pruning, Tree-sitter AST fallback for oversized files, diff-hunk parsing, and per-file structural vector memory (`agent_code_embeddings`).
2. **Wiki Agent** (`wiki-agent/`) — Extracts org-wide and repo-scoped engineering conventions from merged PRs and review feedback (`agent_wiki_knowledge`), with semantic deduplication, reinforcement, and automatic supersession.
3. **PR Review Agent** (`review-agent/`) — Blends Code + Wiki JSON context using a prompt-cache-optimized layout, reviews for **security**, **logic**, and **observability** (silent failures, missing metrics/logs for unforeseen edge cases), validates line anchors before calling GitHub, and records findings/spend atomically.

### Key Design Properties
* **Single Stateful Dependency:** PostgreSQL + `pgvector` serves as relational store, HNSW vector store (`iterative_scan`), durable fair-share job queue (`FOR UPDATE SKIP LOCKED`), spend ledger, and eval store.
* **Multi-Tenant by Design:** `installation_id` isolation across every table, optional PostgreSQL Row-Level Security (RLS), per-tenant concurrency caps, shared GitHub rate-limit cooldowns, and monthly USD spend ceilings.
* **Prompt-Cache First:** Static review rubric and org-wide rules sit at the front of the prompt prefix; per-PR diffs sit last.
* **Offline + Online Evals:** Swappable `GitHubSink` and `CaptureSink` drive the exact same production pipeline against fix-reversal, observability, and clean-PR golden suites with a worst-of-3 promotion gate.

---

## Specifications

| Document | Scope |
|---|---|
| [`spec.md`](./spec.md) | Shared platform architecture, multi-tenant Postgres + `pgvector` DDL, fair-share queue, security/RLS, spend ledger, observability, and cross-agent eval gate |
| [`code-agent/spec.md`](./code-agent/spec.md) | Sandboxed git workspace, pruning, Tree-sitter AST fallback, `agent_code_embeddings`, `CodeContextPayload` contract |
| [`wiki-agent/spec.md`](./wiki-agent/spec.md) | Tribal knowledge extraction, org vs. repo scoping, semantic dedupe/supersession, `WikiGuardrailsPayload` contract |
| [`review-agent/spec.md`](./review-agent/spec.md) | Prompt-cache ordering, observability rubric, diff-hunk anchor validation, `GitHubSink` / `CaptureSink`, online feedback loop |

---

## Repository Hygiene (Public OSS Rules)

This repository is public. Contributors and maintainers must **never** commit:
* GitHub App private keys (`*.pem`, `*.key`), webhook secrets, or OAuth/installation tokens
* `.env` files, database credentials, or LLM API keys
* Proprietary customer/tenant repository code, PR diffs, or private webhook payloads

See [`SECURITY.md`](./SECURITY.md) and [`CONTRIBUTING.md`](./CONTRIBUTING.md) before opening a PR.

---

## Contributing & License

* Contributions welcome — see [`CONTRIBUTING.md`](./CONTRIBUTING.md) and [`CODE_OF_CONDUCT.md`](./CODE_OF_CONDUCT.md).
* Licensed under the [Apache License 2.0](./LICENSE).
