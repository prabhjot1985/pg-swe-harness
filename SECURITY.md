# Security Policy

## Reporting a Vulnerability

**Please do not report security vulnerabilities through public GitHub issues, discussions, or pull requests.**

Instead, report vulnerabilities privately via **GitHub Private Vulnerability Reporting** (under the repository's **Security → Advisories** tab) or email the maintainers directly at `security@<your-domain>.example` (replace with your project's security contact before publishing).

Please include:
* Affected component (`spec.md`, `code-agent`, `wiki-agent`, `review-agent`, webhook handler, or Postgres schema)
* Reproduction steps or proof-of-concept
* Potential tenant-isolation, credential-exposure, or code-execution impact

We aim to acknowledge reports within **48 hours** and provide a remediation timeline within **5 business days**.

---

## Security & Public-Repo Hygiene Guidelines

Because this is a public repository for a multi-tenant AI code review system, all contributors must enforce the following rules:

1. **Zero Secrets in Git:** Never commit `.env` files, GitHub App private keys (`*.pem`, `*.key`), webhook secrets, database passwords, or LLM/embedding API keys. Use placeholder values (`<YOUR_SECRET>`) in examples and tests.
2. **No Tenant or Proprietary Data:** Never commit real customer repository names, `installation_id` records, production webhook payloads, or private code diffs—including inside eval fixtures (`eval_cases`). Use synthetic fixtures or sanitized open-source commits only.
3. **Tenant Isolation Checks:** Any SQL query touching tenant tables (`repositories`, `pull_requests`, `reviews`, `finding_feedback`, `installation_usage_monthly`, `agent_code_embeddings`, `agent_wiki_knowledge`, `jobs`) must scope by `installation_id` and respect RLS boundaries.
4. **Untrusted Repository Execution:** Code under review (especially fork PRs) must never be executed. Git operations must disable hooks (`core.hooksPath=/dev/null`) and local file protocols (`protocol.file.allow=never`).
5. **Observability Without Leakage:** Structured error logs and metrics must include correlation IDs (`installation_id`, `repo_id`, `request_id`), never raw source code, diffs, tokens, or PII.
