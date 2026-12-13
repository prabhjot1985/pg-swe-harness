import { expect, test } from "@playwright/test";

const MOCK_OVERVIEW = {
  window: "30d",
  installation: {
    id: 1,
    account_login: "acme",
    account_type: "Organization",
    status: "active",
    rate_limit_reset_at: null,
    last_webhook_at: new Date().toISOString(),
  },
  attention: { failed_reviews: 0, failed_tasks: 0, active_sandboxes: 1, dead_jobs: 0 },
  settings: {},
  effective: {
    review_mode: "shadow",
    review_model: "gemini-4-neon",
    summary_model: "gemini-4-hydrogen",
    prompt_version: "v1",
    agent_runner: "gemini",
    agent_model: "gemini-4-neon",
    agent_max_turns: 100,
    agent_thinking_budget: 8192,
    task_enabled_repos: ["acme/web"],
    task_max_usd_per_run: "5.00",
    task_max_iterations: 3,
    task_autofix_min_severity: "high",
    task_autofix_ci: true,
    spend_ceiling_usd: "100.00",
  },
  spend: {
    month: "2026-12-01",
    spend_usd: "14.20",
    ceiling_usd: "100.00",
    over_ceiling: false,
    input_tokens: 100000,
    cached_input_tokens: 60000,
    uncached_input_tokens: 40000,
    output_tokens: 15000,
    embedding_tokens: 2000,
    cache_hit_rate: 0.6,
  },
  reviews: {
    total_reviews: 12,
    reviewed_prs: 9,
    shadow_reviews: 12,
    live_reviews: 0,
    total_cost_usd: "2.40",
    avg_cost_per_review_usd: "0.20",
  },
  tasks: {
    total_tasks: 4,
    active_tasks: 1,
    merged_tasks: 2,
    total_cost_usd: "11.80",
    avg_cost_per_task_usd: "2.95",
    runs: {
      total: 5,
      active_sandboxes: 1,
      succeeded: 3,
      failed: 1,
      input_tokens: 80000,
      cached_input_tokens: 50000,
      uncached_input_tokens: 30000,
      output_tokens: 12000,
      visible_output_tokens: 9000,
      thinking_tokens: 3000,
      calls: 18,
      cache_hit_rate: 0.625,
    },
  },
  repositories: [
    {
      id: 10,
      full_name: "acme/web",
      default_branch: "main",
      is_active: true,
      embedding_status: "ready",
      embedding_model: "text-embedding-3-small",
      indexed_files: 420,
      task_enabled: true,
      overrides: {},
      updated_at: new Date().toISOString(),
    },
  ],
  queue: { pending: 0, running: 1, done: 20, dead: 0 },
  dead_jobs: [],
  daily_spend: Array.from({ length: 30 }, (_, idx) => ({
    date: `2026-11-${String(idx + 1).padStart(2, "0")}`,
    spend_usd: idx % 3 === 0 ? "1.25" : "0.30",
  })),
  previous_period: { reviews_count: 8, tasks_count: 3, spend_usd: "9.50" },
};

test("operator sign-in -> dashboard -> live runs stop confirm -> settings tabs", async ({ page }) => {
  let authed = false;

  await page.route("**/auth/me", async (route) => {
    await route.fulfill({
      json: {
        authenticated: authed,
        oauth_enabled: false,
        operator_login_enabled: true,
        github_app_slug: "agentharness",
        install_url: null,
        user: authed
          ? {
              login: "operator",
              auth_kind: "operator",
              is_operator: true,
              avatar_url: null,
              installation_ids: [],
              session_expires_at: new Date(Date.now() + 3_600_000).toISOString(),
            }
          : null,
        installations: authed
          ? [
              {
                id: 1,
                account_login: "acme",
                account_type: "Organization",
                status: "active",
                role: "admin",
                review_mode: "shadow",
                active_sandboxes: 1,
                spend_usd: "14.20",
                ceiling_usd: "100.00",
              },
            ]
          : [],
      },
    });
  });

  await page.route("**/auth/operator", async (route) => {
    authed = true;
    await route.fulfill({
      json: { authenticated: true, user: { login: "operator", is_operator: true } },
    });
  });

  await page.route("**/api/portal/config", async (route) => {
    await route.fulfill({
      json: {
        oauth_enabled: false,
        operator_login_enabled: true,
        github_app_slug: "agentharness",
        install_url: null,
        available_models: ["gemini-4-neon", "gemini-4-hydrogen"],
        available_runners: ["gemini", "claude-code"],
        defaults: {
          review_mode: "shadow",
          review_model: "gemini-4-neon",
          summary_model: "gemini-4-hydrogen",
          agent_runner: "gemini",
          agent_model: "gemini-4-neon",
          agent_max_turns: 100,
          agent_thinking_budget: 8192,
          task_max_usd_per_run: "5.00",
          task_max_iterations: 3,
          spend_default_ceiling_usd: "20",
          spend_max_ceiling_usd: "500",
        },
      },
    });
  });

  await page.route("**/api/portal/installations", async (route) => {
    await route.fulfill({
      json: {
        installations: [
          {
            id: 1,
            account_login: "acme",
            account_type: "Organization",
            status: "active",
            role: "admin",
            review_mode: "shadow",
            active_sandboxes: 1,
            spend_usd: "14.20",
            ceiling_usd: "100.00",
          },
        ],
      },
    });
  });

  await page.route("**/api/portal/installations/1/overview*", async (route) => {
    await route.fulfill({ json: MOCK_OVERVIEW });
  });

  await page.route("**/api/portal/installations/1/tasks*", async (route) => {
    await route.fulfill({
      json: {
        tasks: [
          {
            id: 42,
            repo: "acme/web",
            source: "github_issue",
            source_key: "acme/web#42",
            source_url: "https://github.com/acme/web/issues/42",
            requested_by: "alice",
            title: "Fix pagination offset",
            status: "running",
            branch: "agent/fix-42",
            pr_number: null,
            iterations: 1,
            spend_usd: "0.45",
            last_error: null,
            created_at: new Date().toISOString(),
            updated_at: new Date().toISOString(),
            latest_run_id: 99,
            latest_run_status: "running",
            latest_phase: "implementing",
            latest_runner: "gemini",
            latest_model: "gemini-4-neon",
            latest_heartbeat_at: new Date().toISOString(),
            latest_cost_usd: "0.45",
          },
        ],
        total: 1,
        limit: 50,
        offset: 0,
        has_more: false,
        runs: { sandboxes: 1, succeeded: 0, failed: 0, cost_usd: "0.45" },
      },
    });
  });

  await page.route("**/api/portal/installations/1/secrets", async (route) => {
    await route.fulfill({
      json: {
        secrets: [
          { provider: "anthropic", configured: false, hint: null, updated_by: null, updated_at: null },
          { provider: "gemini", configured: true, hint: "••••1234", updated_by: "operator", updated_at: new Date().toISOString() },
          { provider: "openai", configured: false, hint: null, updated_by: null, updated_at: null },
        ],
      },
    });
  });

  await page.route("**/api/portal/installations/1/audit*", async (route) => {
    await route.fulfill({
      json: {
        events: [
          {
            id: 1,
            installation_id: 1,
            actor: "operator",
            action: "portal PATCH /api/portal/installations/1/settings",
            method: "PATCH",
            path: "/api/portal/installations/1/settings",
            request_id: "req-1",
            meta: {},
            created_at: new Date().toISOString(),
          },
        ],
        total: 1,
        limit: 50,
        offset: 0,
        has_more: false,
      },
    });
  });

  await page.goto("/");
  await page.getByPlaceholder("Enter operator token…").fill("admin-token");
  await page.getByRole("button", { name: /Sign in as Operator/i }).click();

  await expect(page.getByRole("heading", { name: "acme" })).toBeVisible();
  await page.getByRole("link", { name: /Live Runs/i }).click();
  await expect(page.getByText("#42 · Fix pagination offset")).toBeVisible();

  // Stop requires confirmation dialog
  await page.getByRole("button", { name: "Stop" }).click();
  await expect(page.getByText("Stop task #42?")).toBeVisible();
  await page.getByRole("button", { name: "Cancel" }).click();

  // Navigate to Settings -> Audit Log tab
  await page.getByRole("link", { name: "Settings" }).click();
  await page.getByRole("tab", { name: /Audit Log/i }).click();
  await expect(page.getByText("/api/portal/installations/1/settings")).toBeVisible();
});
