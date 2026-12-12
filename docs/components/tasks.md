# Task Orchestrator (`harness/tasks/`)

Turns a GitHub Issue, Projects v2 item, or `/agent` comment into a tested draft PR and iterates on review findings and CI failures ([orchestrator.py](../../harness/tasks/orchestrator.py)).

## Data flow

```
Trigger (label `agent:ready`, `/agent`, Projects v2 `Agent Ready`)
  ──► task_intake.start_or_restart() ──► tasks row + task_start job
                                                │
                                                ▼
                                     handle_task_start (worker)
   1. Verify actor repo permission (`write`+), repo opt-in, spend ceiling, iteration budget
   2. Enforce per-install & cluster sandbox concurrency caps (Defer 30s if full)
   3. Fetch TaskSpec + `.agentharness/config.yml` at base_sha + Code/Wiki context
   4. Insert `task_runs` row with sha256(run_token) + run_spec + deadline_at
   5. Mint read-only repo-scoped token -> SandboxProvider.launch()
                                                │
                         ┌──────────────────────┘
                         ▼
         [Ephemeral Sandbox] ──► POST /task-runs/{id}/complete ──► task_finalize job
                                                                         │
                                                                         ▼
                                                           handle_task_finalize (worker)
   1. Verify git bundle + run guardrails.check() (forbidden paths, size caps, secrets)
   2. Strip injected harness marker section from instruction files
   3. Push `agent/<n>-<slug>` with `--force-with-lease` (never force-pushes human commits)
   4. Open/update draft PR (`agent-authored`), update `pull_requests` + issue/Project status
                                                                         │
   Review findings (`on_review`), `check_suite` failures, `/agent fix` ◄─┘
```

## Important code pieces

- **Task sources (`harness/tasks/sources.py`):**
  - `IssueSource` handles `github_issue` and `pr_comment` items: fetches issue/PR comments (filtering out bot messages and `/agent` trigger comments), labels `agent:ready` ↔ `agent:working` ↔ `agent:pr-open`, and posts templated status comments marked with `<!-- pg-swe-harness:task -->`.
  - `ProjectSource` resolves Projects v2 node IDs via GraphQL (`PROJECT_ITEM_QUERY`) and updates the board's `Status` field (`In Progress`, `In Review`).
- **Prompt & untrusted text isolation (`harness/tasks/spec.py`):**
  - `render_prompt` wraps issue bodies, comments, and feedback in `<untrusted_issue_content>` / `<untrusted_feedback>` blocks with `escape_untrusted` escaping closing tags.
  - `render_instructions` generates the harness block (`MARKER_START`..`MARKER_END`) for `CLAUDE.md`, `AGENTS.md`, or `GEMINI.md` containing forbidden paths, team rules, related files, and repo test/lint commands.
  - `TaskRunResult` validates sandbox reports with strict size limits; `sanitize_md` strips raw HTML and harness markers before writing PR bodies.
- **Authoritative worker guardrails (`harness/tasks/guardrails.py`):**
  - `_strip_instructions` commits removal of `<!-- pg-swe-harness:instructions:... -->` from `CLAUDE.md`, `AGENTS.md`, `GEMINI.md`, and `.openhands/microagents/repo.md`.
  - `check()` rejects: non-fast-forward or unrelated git history, forbidden paths (`.github/workflows/**`, `.agentharness/**`, `**/*.pem`, `**/.env*`, plus tenant extensions), `max_changed_files` / `max_changed_lines` overages (excluding pruned files), and `scan_secrets()` hits (AWS, GitHub, private keys, Slack, Anthropic, OpenAI, Google, Stripe keys, plus high-entropy secret assignments).
  - Test file/config edits and skip markers (`@pytest.mark.skip`, `#[ignore]`, etc.) emit warning `flags` in the PR body.
- **Sandbox providers (`harness/tasks/sandbox.py`):**
  - `DockerProvider`: calls the Docker Engine API over `/var/run/docker.sock` (`httpx.AsyncHTTPTransport`), attaching containers (`harness-run-<run_id>`) to `harness-sandbox` with `NanoCpus`, `Memory`, `PidsLimit: 4096`, `no-new-privileges`, and dropped capabilities (`NET_RAW`, `NET_ADMIN`, `SYS_ADMIN`).
  - `FargateProvider`: calls AWS ECS `RunTask` / `DescribeTasks` / `StopTask` (`assignPublicIp: DISABLED`) with `pg-swe-harness[aws]`.
- **Reaper (`orchestrator.py:reap`):**
  - Terminates sandboxes past `deadline_at` (retries once), marks silent/stopped sandboxes failed, recovers stuck `reporting` runs missing a `task_finalize` job, kills `cancelled` runs, and removes orphan containers/tasks.
