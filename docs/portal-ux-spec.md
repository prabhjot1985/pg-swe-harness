# M3 Tenant Portal & Live Run UX Specification

> Design and component specification for the **AgentHarness** Tenant Portal (`portal/`), served alongside the API in Docker Compose on port `3000`.

---

## 1. Visual Design System

The portal is a semantic-token operational console designed for fast scanning of live sandbox runs, token/spend telemetry, shadow review labeling, and repository governance across both light and dark environments.

### Semantic Design Tokens (`portal/src/index.css`)
Components use **role tokens** (`--canvas`, `--surface`, `--surface-2`, `--surface-3`, `--border`, `--border-strong`, `--fg`, `--fg-muted`, `--fg-subtle`, `--accent`, `--success`, `--warning`, `--danger`, `--info`, `--neutral`) mapped via Tailwind v4 `@theme inline`.

Supported themes (`ThemeContext`):
- **Primary:** `system` (follows `prefers-color-scheme`), `light`, `dark`
- **Optional palettes:** `midnight`, `nord`, `sunset`

Table density (`data-density`): `comfortable` (default) and `compact`, toggled from the user menu or `⌘K` command palette.

### Typography & Spacing
- **UI font:** Self-hosted **Inter Variable** (`@fontsource-variable/inter`), `14px` (`text-sm`) base body/table size, `12px` metadata, `11px` badges.
- **Monospace font (`font-mono`):** Self-hosted **JetBrains Mono Variable** (`@fontsource-variable/jetbrains-mono`) with `tabular-nums` (`tabular` utility) for KPIs, USD amounts, token counts, SHAs, branch names, job IDs, and sandbox logs.
- **Accessibility:** Global `:focus-visible` ring, `prefers-reduced-motion` support, `aria-live="polite"` on live activity timelines/logs, and Radix primitives (`Dialog`, `AlertDialog`, `Popover`, `DropdownMenu`, `Switch`, `Tabs`, `Tooltip`).

### Reusable UI Primitives (`portal/src/ui/`)
`Button`, `LinkButton`, `Card` (`CardHeader`, `CardBody`, `CardFooter`, `DescriptionList`), `PageHeader` (`Breadcrumbs`), `Field`, `Input`, `SearchInput`, `Select`, `Textarea`, `Switch`, `Checkbox`, `SegmentedControl`, `Tabs`, `Dialog`, `Sheet`, `ConfirmProvider` (`useConfirm` with optional `typeToConfirm`), `Banner`, `Skeleton` (`SkeletonStatGrid`, `SkeletonCard`, `PageSkeleton`, `TopProgress`), `EmptyState`, `Badge` / `StatusBadge` (humanized labels + icons), `Timestamp`, `DataTable` (sticky header, sortable columns, row navigation), `QueryError`, `Pagination`, `Tooltip`, and `ErrorBoundary`.

---

## 2. Authentication, Session Security & RBAC

Two sign-in modes are supported alongside enterprise session controls:

1. **GitHub OAuth Sign-In** (when `HARNESS_GITHUB_OAUTH_CLIENT_ID` and `HARNESS_GITHUB_OAUTH_CLIENT_SECRET` are set):
   - Primary CTA on the split-screen Sign-In view (`GET /auth/github/login`).
   - Exchanges code, queries `/user` and `/user/installations`, checks org/repo admin permissions, and stores an encrypted session in `portal_sessions` with `HttpOnly; SameSite=Lax` cookie.
2. **Local Operator Token Sign-In** (when `HARNESS_ADMIN_TOKEN` is configured):
   - Tucked behind "Use operator token" disclosure when OAuth is also enabled; `POST /auth/operator` issues an operator session (`is_operator = true`).
3. **401 Handling & Session Guard:**
   - Any non-`/auth/` API `401` triggers the global `onUnauthorized` handler, preserving the current URL in `sessionStorage` and showing the Sign-In view with a "Your session expired" banner.
   - `SessionGuard` warns 5 minutes before `session_expires_at`.
   - `POST /auth/logout-all` revokes all active sessions for the signed-in user.
4. **Per-Installation RBAC (`installation_members`):**
   - Roles: `viewer` (read-only), `labeller` (read + label shadow findings), `admin` (full control).
   - GitHub org/repo admins and operators automatically receive `admin` access.
   - Backend endpoints enforce `ScopedViewer`, `ScopedLabeller`, and `ScopedAdmin`; UI controls display disabled tooltips explaining required role.

---

## 3. Information Architecture & Screens

### Persistent Shell (`Layout`)
- **Collapsible Sidebar (`256px` / `64px` rail on desktop, slide-over drawer on mobile):**
  - `BrandMark` (`AgentHarness` or `VITE_BRAND_NAME`).
  - `InstallationSwitcher`: searchable Radix `Popover` combobox showing org avatar/initials, review-mode badge, spend/ceiling mini progress bar, role badge, Sync button, and `+ Install GitHub App`.
  - Navigation links: `Dashboard` (`/`), `Live Runs` (`/tasks`), `PR Reviews` (`/reviews`), `Shadow Reviews` (`/shadow`), `Wiki Governance` (`/wiki`), `Setup Wizard` (`/onboarding`), `Settings` (`/settings`).
  - Footer: version & commit SHA.
- **Top Header Bar:** Mobile menu trigger, `⌘K` / `Ctrl+K` `CommandPalette` (jump to page, switch org, jump to `#task-id`, change theme/density), active role badge, and user menu (`avatar_url`, theme selector, density toggle, session expiry, Sign out, Sign out all sessions).

### Screen 1: Dashboard (`/` — `DashboardPage`)
- URL-synced window (`24h`, `7d`, `30d`, `all`) and repo filters.
- **Needs Attention Strip:** Active sandboxes, failed PR reviews, failed/exhausted tasks, and dead jobs.
- **Top KPI Row (4 cards):** Monthly Spend vs Ceiling (with window delta), Cost per Task & PR, Prompt-Cache Hit Rate, Queue & Sandboxes.
- **30-Day Spend Sparkline & Forecast:** Daily spend trend SVG + projected ceiling-hit callout.
- **Token Breakdown (`TokenBreakdownBar`):** Compact token counts with exact-number tooltips.
- **Repositories & Code Index (`DataTable`):** Search/filter, one-click Re-index / Re-index Pending, CSV export.
- **Dead Jobs (`DataTable`):** Individual Retry, confirmed Retry All Dead, CSV export.

### Screen 2: Live Runs & Task Detail (`/tasks` & `/tasks/:taskId`)
- **Task List (`/tasks` — `TasksPage`):**
  - Saved-view tabs (`All tasks`, `Running`, `Failed`, `Merged`), status filter, search, and CSV export.
  - Auto-polls every 6s when any visible task is live and flashes rows whose status/phase updates.
  - Inline confirmed **Stop** (`useConfirm`) and **Retry** actions.
- **Task Detail (`/tasks/:taskId` — `TaskDetailPage`):**
  - Sticky header with breadcrumbs, `StatusBadge`, `Live SSE` pill, confirmed **Stop Task**, and **Retry Task**.
  - `DescriptionList` metadata card, 7-stage Execution Pipeline stepper, Run tabs, per-run budget & token breakdown.
  - `aria-live="polite"` Activity Timeline with **Auto-follow** toggle.
  - Sandbox Log Tail with ANSI stripping, line filter, Copy, and `.log` download.

### Screen 3: Setup Wizard (`/onboarding` — `OnboardingPage`)
- 3-step guided wizard: **1. Connect GitHub** → **2. Select Repositories** (task enablement switches) → **3. Models & Spend Cap** (validated inputs) → Completion summary with links to Dashboard, BYOK Keys, and Members.

### Screen 4: Tabbed Settings (`/settings?tab=...` — `SettingsPage`)
- **General & Models:** Inline-validated defaults form (checks min/max ceiling against `spend_max_ceiling_usd`, prevents blank-to-`$0` ceiling saves, disables Save until dirty & valid, warns on unsaved changes when switching tabs).
- **Repositories:** Searchable `DataTable` with task `Switch` and a Radix `Sheet` for per-repo overrides showing inherited values as placeholders and a "Clear overrides" button.
- **API Keys (BYOK):** Anthropic, Gemini, OpenAI cards with AES-256-GCM status and `typeToConfirm` removal dialog.
- **Members & Roles:** Manage `viewer`, `labeller`, and `admin` members (`GET/PUT/DELETE .../members`) + Enterprise SSO (SAML/OIDC) roadmap card.
- **Audit Log:** Persistent `audit_events` `DataTable` with actor/path search, HTTP method filter, `Pagination`, and CSV/JSON export.

### Screen 5: PR Reviews, Shadow Reviews & Wiki Governance (`/reviews`, `/shadow`, `/wiki`)
- **`ReviewsPage`:** URL-synced filters, expandable findings, CSV export, Rerun Review with toast feedback.
- **`ShadowReviewsPage`:** Optimistic `Valid` / `Invalid` / `Nit` finding labeling (`labeller`+), readiness table, and `typeToConfirm` **Promote to Live** (`admin`).
- **`WikiRulesPage`:** URL-synced filters, `Team Rules` & `Conflicts & Promotions` tabs, Seed Manual Rule form (`280`-char counter), confirmed Deprecate & Dismiss actions, and CSV export.

---

## 4. API Route Map & RBAC

| Area | Route | Auth / RBAC |
|---|---|---|
| Auth | `POST /auth/operator`, `GET /auth/github/login`, `GET /auth/github/callback`, `GET /auth/github/install-callback`, `POST /auth/refresh-installations`, `POST /auth/logout`, `POST /auth/logout-all`, `GET /auth/me` | Public login/callback endpoints; `/auth/logout-all` requires `PortalUser` |
| Config & Installations | `GET /api/portal/config`, `GET /api/portal/installations` | Public-safe config; installations filtered by admin/member scope + `role` |
| Read Endpoints | `GET .../overview`, `GET .../settings`, `GET .../secrets`, `GET .../jobs`, `GET .../tasks`, `GET .../tasks/{id}`, `GET .../tasks/{id}/stream`, `GET .../wiki/rules`, `GET .../wiki/candidates`, `GET .../reviews`, `GET .../reviews/shadow`, `GET .../reviews/shadow/report`, `GET .../audit`, `GET .../members` | `ScopedViewer` (`viewer`+) |
| Shadow Labelling | `PUT .../reviews/{review_id}/findings/{finding_id}/label` | `ScopedLabeller` (`labeller`+, audited) |
| Mutations | `PUT/PATCH .../settings`, `PUT/DELETE .../secrets/{provider}`, `POST .../repositories/...`, `POST .../jobs/...`, `POST .../tasks/{id}/cancel\|retry`, `POST/PATCH .../wiki/...`, `POST .../reviews/rerun\|promote-live`, `PUT/DELETE .../members/{github_login}` | `ScopedAdmin` (`admin`, audited to logs & `audit_events`) |
