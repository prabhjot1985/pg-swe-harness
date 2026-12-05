# Contributing to pg-swe-harness

Thank you for contributing! We follow a **spec-first, eval-gated** workflow so architectural invariants (multi-tenancy, Postgres isolation, prompt caching, and precision/recall) stay consistent across all three agents.

---

## 1. Public Repo Guidelines

Before pushing any commit or opening a PR:
* **No secrets or private keys:** Never commit `.env*`, `*.pem`, `*.key`, API keys, or webhook secrets.
* **No private code or tenant data:** Eval cases and test fixtures must use synthetic code or permissively licensed open-source snippets—never private company diffs or customer data.
* **Keep docs & schemas aligned:** Any change to shared PostgreSQL tables, JSON contracts (`CodeContextPayload`, `WikiGuardrailsPayload`, `ReviewResultPayload`), or config keys must update the relevant `spec.md` in the same PR.

---

## 2. Development Workflow

1. **Open or reference an issue** for major schema, agent-boundary, or prompt changes.
2. **Fork & branch** from `main` using a descriptive branch name (`feat/code-agent-ast`, `fix/wiki-dedupe`, `docs/eval-suite`).
3. **Follow the 3-agent boundaries:**
   * `code-agent/` owns git/AST/structural vectors (`agent_code_embeddings`).
   * `wiki-agent/` owns tribal knowledge extraction & lookup (`agent_wiki_knowledge`).
   * `review-agent/` owns prompt assembly, anchor validation, `GitHubSink`/`CaptureSink`, and `reviews`/`finding_feedback`.
4. **Respect observability & failure standards:** New boundary operations, async jobs, and unexpected fallback branches must emit structured logs and metrics without leaking secrets or PII (see [`review-agent/spec.md` §2.1](./review-agent/spec.md#21-observability--eye-for-the-unforeseen-rubric-category--observability)).
5. **Run evals for prompt/retrieval/pruning changes:** Changes to prompts, rubrics, `context_k`, or `prune.patterns` must pass the worst-of-3 offline eval gate defined in [`spec.md` §8](./spec.md#8-cross-agent-evaluation--promotion-gate).

---

## 3. Commit & Pull Request Conventions

* Use clear, imperative commit messages (Conventional Commits recommended: `feat:`, `fix:`, `docs:`, `test:`, `chore:`).
* Keep PRs focused and small.
* Complete every item in the [Pull Request Template](./.github/PULL_REQUEST_TEMPLATE.md).
* By submitting a contribution, you agree that your work will be licensed under the [Apache License 2.0](./LICENSE).
