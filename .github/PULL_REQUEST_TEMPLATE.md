## Summary

<!-- Describe what changed and why. Link the relevant issue(s) if applicable. -->

## Affected Components
- [ ] Platform / Shared Postgres Schema (`spec.md`)
- [ ] Code Agent (`code-agent/`)
- [ ] Wiki Agent (`wiki-agent/`)
- [ ] PR Review Agent (`review-agent/`)
- [ ] Docs / CI / OSS Tooling

## Checklist
- [ ] Specs (`spec.md` / agent `spec.md`) updated if schema, JSON payloads, or config keys changed
- [ ] All tenant queries preserve `installation_id` scoping / RLS compatibility
- [ ] New boundary, async, or fallback error paths emit structured logs/metrics (without logging secrets, PII, or diffs)
- [ ] No secrets, `.env` files, private keys, or real tenant/customer data included
- [ ] Relevant tests / worst-of-3 offline evals pass (if prompts, retrieval, or pruning changed)
