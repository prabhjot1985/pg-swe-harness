# M3 Tenant Portal & Live Run UX Specification

> Design and component specification for the local-first **pg-swe-harness** Tenant Portal (`portal/`), served alongside the API in Docker Compose on port `3000`.

---

## 1. Visual Design System

The portal is a dark-first operational engineering console designed for fast scanning of live sandbox runs, token/spend telemetry, shadow review labeling, and repository settings.

### Color Palette & Surface Hierarchy
| Token / Role | Tailwind Utility | Hex | Usage |
|---|---|---|---|
| Canvas background | `bg-zinc-950` | `#09090b` | Root viewport, terminal panes |
| Primary surface | `bg-zinc-900` | `#18181b` | Cards, sidebar, tables, drawers |
| Elevated surface | `bg-zinc-800/70` | `#27272a` | Hover states, table headers, active nav |
| Subtle border | `border-zinc-800` | `#27272a` | Card & table dividers |
| Strong border | `border-zinc-700` | `#3f3f46` | Inputs, interactive pills, focus rings |
| Primary text | `text-zinc-100` | `#f4f4f5` | Headings, values, primary copy |
| Muted text | `text-zinc-400` | `#a1a1aa` | Labels, timestamps, secondary metadata |
| Primary accent | `emerald-500` / `emerald-400` | `#10b981` | Healthy, live, merged, valid, active CTA |
| Warning accent | `amber-500` / `amber-400` | `#f59e0b` | Shadow mode, iterating, queued, nit, nearing ceiling |
| Danger accent | `rose-500` / `rose-400` | `#f43f5e` | Failed, dead job, invalid, over ceiling, stop button |
| Info / live accent | `sky-500` / `sky-400` | `#0ea5e9` | Running sandbox, SSE connected, thinking tokens |

### Typography & Spacing
- **UI font:** System UI sans (`Inter`, `-apple-system`, `BlinkMacSystemFont`, `Segoe UI`, sans-serif).
- **Monospace font (`font-mono`):** Used for all numeric KPIs (`tabular-nums`), USD amounts, token counts, SHAs, branch names, job IDs, and live sandbox log tails.
- **Layout grid:** Fixed `240px` left sidebar on desktop (collapsible drawer on mobile) + fluid main content area (`max-w-7xl mx-auto px-6 py-6`).

---

## 2. Authentication & Tenancy Flows

Two sign-in modes are supported so both multi-tenant GitHub OAuth deployments and local `make up` setups work seamlessly:

1. **GitHub OAuth Sign-In** (enabled when `HARNESS_GITHUB_OAUTH_CLIENT_ID` and `HARNESS_GITHUB_OAUTH_CLIENT_SECRET` are set):
   - User clicks **Sign in with GitHub** → `GET /auth/github/login` sets an `HttpOnly` CSRF `harness_oauth_state` cookie and redirects to GitHub's OAuth authorize endpoint.
   - Callback `GET /auth/github/callback` exchanges the code, queries `/user` and `/user/installations`, checks organization admin membership (`/user/memberships/orgs/{org}`) or repository admin permissions, stores an encrypted session in `portal_sessions`, and sets the `HttpOnly; SameSite=Lax` `harness_session` cookie.
   - **RBAC:** GitHub users may only view and mutate installations where they are an owner/admin (`403 Forbidden` otherwise).
2. **Local Operator Token Sign-In** (always available when `HARNESS_ADMIN_TOKEN` is configured):
   - User enters `HARNESS_ADMIN_TOKEN` on the sign-in screen → `POST /auth/operator` verifies the token in constant time and issues an operator `harness_session` cookie (`is_operator = true`) with access to all installations.
3. **Post-Install GitHub App Redirect:**
   - GitHub App installation redirects to `GET /auth/github/install-callback?installation_id=...&setup_action=...`, refreshes the user's installation list when signed in via GitHub, and redirects to `/onboarding?installation_id=...&setup_action=...` with a confirmation banner.

---

## 3. Information Architecture & Screens

### Persistent Shell (`Layout`)
- **Left Sidebar (`240px`):**
  - Brand mark (`pg-swe-harness` + active mode badge).
  - **Installation Switcher:** Dropdown listing accessible installations (`account_login`, review mode pill, status) plus a **+ Install GitHub App** link (when `HARNESS_GITHUB_APP_SLUG` is configured) and **Refresh** button.
  - **Navigation Links:**
    - `Dashboard` (`/`)
    - `Live Runs` (`/tasks`) — shows live running sandbox count badge
    - `Onboarding & Settings` (`/onboarding`)
    - `Shadow Reviews` (`/shadow`) — shows unlabeled finding count when in shadow mode
    - `Wiki Governance` (`/wiki`)
  - **Footer:** Signed-in user login/avatar, role badge (`Operator` or `GitHub Admin`), and **Sign out** button.

### Screen 1: Dashboard (`/` — `DashboardPage`)
- **Top KPI Row (4 cards):**
  1. **Monthly Spend vs Ceiling:** `$spent / $ceiling` with segmented progress bar (emerald `<75%`, amber `75–95%`, rose `>=95%`), over-ceiling badge.
  2. **Cost Efficiency:** Average cost per task and average cost per review (`USD`).
  3. **Prompt-Cache Hit Rate:** Percentage of input tokens served from cache (`cached / total_input`), plus total LLM call count.
  4. **Sandboxes & Queue:** Active sandboxes (`starting`/`running`), pending jobs, and dead jobs count.
- **Token Breakdown Panel (`TokenBreakdownBar`):**
  - Visual stacked bar + numeric table breaking down **Uncached Input**, **Cached Input**, **Visible Output**, **Thinking Output**, and **Embedding Tokens** across task runs and monthly usage.
- **Repositories & Code Index (`repo_backfill`) Table:**
  - Columns: Repository (`full_name`), Default Branch, Active state, Tasks Enabled badge, Index Status (`ready` / `backfilling` / `pending`), Indexed Files count, Model, and one-click **Re-index** action (`POST .../repositories/{repo_id}/reindex`).
- **Queue Health & Dead Jobs Table:**
  - Queue counts (`pending`, `running`, `done`, `dead`) and list of recent dead jobs showing `id`, `kind`, `attempts/max_attempts`, `last_error`, `finished_at`, and one-click **Retry** (`POST .../jobs/{job_id}/retry`).

### Screen 2: Live Runs & Activity Viewer (`/tasks` & `/tasks/:taskId`)
- **Task List (`/tasks` — `TasksPage`):**
  - Filter by status (`all`, `queued`, `running`, `awaiting_review`, `iterating`, `pr_merged`, `pr_closed`, `failed`, `cancelled`, `budget_exhausted`) and repository search.
  - Table showing source key & link, title, status badge, current sandbox phase (`cloning`, `setup`, `running`, `verifying`, `reporting`), heartbeat age, iterations, spend USD, PR link, and inline **Stop** / **Retry** buttons.
- **Task Detail & Live Stream (`/tasks/:taskId` — `TaskDetailPage`):**
  - Connects via `EventSource` to `GET /api/portal/installations/{iid}/tasks/{taskId}/stream` with a live status pill (`Live SSE` / `Reconnecting` / `Terminal`).
  - Header with issue/PR links, task status badge, and one-click **Stop** (`POST .../cancel`) or **Retry** (`POST .../retry`).
  - **Run Tabs:** Switch between `iteration.attempt` runs (defaults to latest run).
  - **Per-Run Budget & Token Breakdown:** Run USD vs `budget_usd` progress bar + exact breakdown of **Uncached Input**, **Cached Input**, **Visible Output**, **Thinking Tokens**, **LLM Calls**, and **Cache Hit Rate**.
  - **Live Phase & Activity Timeline:** Chronological stream of `task_run_events` (`status`, `step`, `guardrails`, `error`) with phase pills, timestamps, and messages.
  - **Live Log Tail & Verification Pane:** Monospace scrollable terminal showing `last_log_tail` (updated live from sandbox heartbeats) alongside verification test/lint outcomes and sanitized `summary_md`.

### Screen 3: Onboarding & Repo Settings (`/onboarding` — `OnboardingPage`)
- **GitHub App Install Banner & CTA:**
  - Displays post-install banner when redirected with `?installation_id=...&setup_action=...`.
  - Prominent **Install GitHub App** button opening `https://github.com/apps/<slug>/installations/new` and **Refresh Installations** trigger.
- **Repository Checklist & Per-Repo Model Tiering:**
  - Table of installation repositories with:
    - Toggle switch for **Tasks Enabled** (updates `task.enabled_repos` via `PATCH .../settings`).
    - Expandable/inline **Per-Repo Overrides** drawer: `review_mode` (`shadow`/`live`), `review_model`, `summary_model`, `agent_runner` (`gemini`/`claude-code`/`codex`), `agent_model`, `agent_max_turns`, `thinking_budget`, `max_usd_per_run`, and **Clear Repo Overrides**.
- **Installation Defaults Form:**
  - Review Mode (`shadow` vs `live`), Review Model, Summary Model, Coding Runner, Coding Model, Max Turns, Thinking Budget, Max USD per Run, Monthly Spend Ceiling USD, Max Iterations, Autofix Min Severity, Autofix CI toggle.
  - Saved via `PATCH /api/portal/installations/{iid}/settings` so partial changes never erase other fields.
- **BYOK Provider Keys Panel:**
  - Separate cards for **Anthropic**, **Google Gemini**, and **OpenAI** showing `Configured (••••abcd)` or `Not configured`, last updated actor/timestamp, input to save/rotate key (`PUT .../secrets/{provider}`), and **Remove** (`DELETE .../secrets/{provider}`). Plaintext keys are encrypted at rest with AES-256-GCM and never returned by the API.

### Screen 4: Shadow Reviews (`/shadow` — `ShadowReviewsPage`)
- **Readiness Verdict Banner:**
  - Shows overall status (`Ready for Live` vs `Not Ready`), target vs actual metrics (`days >= shadow_min_days`, `labeled >= shadow_min_labeled`, `precision >= shadow_precision_target`), explicit blocker bullets, and a **Promote to Live** button (`POST .../reviews/promote-live`).
- **Config Summary Table:** Breakdown by `(prompt_version, model)` with reviews count, findings/review, label coverage, precision, cost/review, and `by_category` pills.
- **Shadow Findings Workbench:**
  - Toggle **Unlabeled only** filter.
  - Each review groups its findings showing file, line range, severity badge, category, title, body, and one-click **`Valid`**, **`Invalid`**, **`Nit`** buttons + optional note (`PUT .../reviews/{review_id}/findings/{finding_id}/label`), updating precision & counts immediately.

### Screen 5: Wiki Governance (`/wiki` — `WikiRulesPage`)
- **Tabs:** `Team Rules` and `Conflicts & Promotions`.
- **Team Rules Tab:**
  - Filter by status (`active`, `deprecated`, `superseded`, `all`), scope (`All`, `Org-wide`, or specific repo), and `Flagged only`.
  - **Seed Manual Rule** form (`installation_id`, optional `repo_id`, `topic_category`, `rule_description` <= 280 chars) calling `POST .../wiki/rules`.
  - Rule cards/rows showing scope badge (`Org` or `owner/repo`), `source_type`, `topic_category`, confidence bar, reinforcement count, `injected` status badge, and one-click **Promote to Org** (`PATCH` `promote` for repo rules) or **Deprecate** (`PATCH` `deprecate`).
- **Candidates Tab:**
  - **Conflict Candidates:** Open repo rules contradicting an org rule with one-click **Dismiss** (`POST .../wiki/candidates/{id}/dismiss`).
  - **Promotion Candidates:** Equivalent rules seen across 2+ repositories with one-click **Promote to Org**.

---

## 4. API Route Map & RBAC

| Area | Route | Auth / RBAC |
|---|---|---|
| Auth | `POST /auth/operator`, `GET /auth/github/login`, `GET /auth/github/callback`, `GET /auth/github/install-callback`, `POST /auth/refresh-installations`, `POST /auth/logout`, `GET /auth/me` | Public login/callback endpoints; `/auth/me` returns session state |
| Config | `GET /api/portal/config` | Public-safe model/runner/OAuth metadata |
| Installations | `GET /api/portal/installations` | Authenticated (`is_operator` sees all; GitHub user sees `installation_ids`) |
| Overview & Settings | `GET .../overview`, `GET/PUT/PATCH .../settings` | `require_installation_access` |
| BYOK Secrets | `GET .../secrets`, `PUT/DELETE .../secrets/{provider}` | `require_installation_access` (audited) |
| Repos & Jobs | `POST .../repositories/{repo_id}/reindex`, `GET .../jobs`, `POST .../jobs/{job_id}/retry` | `require_installation_access` (audited) |
| Live Tasks | `GET .../tasks`, `GET .../tasks/{task_id}`, `GET .../tasks/{task_id}/stream`, `POST .../tasks/{task_id}/cancel`, `POST .../tasks/{task_id}/retry` | `require_installation_access` (audited) |
| Wiki | `GET/POST .../wiki/rules`, `PATCH .../wiki/rules/{rule_id}`, `GET .../wiki/candidates`, `POST .../wiki/candidates/{id}/dismiss` | `require_installation_access` (audited) |
| Shadow Reviews | `GET .../reviews/shadow`, `PUT .../reviews/{review_id}/findings/{finding_id}/label`, `GET .../reviews/shadow/report`, `POST .../reviews/promote-live` | `require_installation_access` (audited) |
