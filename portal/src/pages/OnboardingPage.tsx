import React, { useCallback, useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { CheckCircle2, ExternalLink, KeyRound, Save, Trash2 } from "lucide-react";
import {
  api,
  InstallationOverview,
  ProviderSecret,
  RepoOverride,
  RepositoryInfo,
} from "../api/client";
import { EmptyState } from "../components/EmptyState";
import { StatusBadge } from "../components/StatusBadge";
import { ThemeSwitcher } from "../components/ThemeSwitcher";
import { useAuth } from "../context/AuthContext";

export function OnboardingPage() {
  const { me, config, selectedId, refreshInstallations } = useAuth();
  const [searchParams] = useSearchParams();
  const [overview, setOverview] = useState<InstallationOverview | null>(null);
  const [secrets, setSecrets] = useState<ProviderSecret[]>([]);
  const [editingRepo, setEditingRepo] = useState<string | null>(null);
  const [repoDraft, setRepoDraft] = useState<RepoOverride>({});
  const [repoQuery, setRepoQuery] = useState("");
  const [onlyEnabledRepos, setOnlyEnabledRepos] = useState(false);
  const [secretInputs, setSecretInputs] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  // Installation defaults form state
  const [reviewMode, setReviewMode] = useState("shadow");
  const [reviewModel, setReviewModel] = useState("");
  const [summaryModel, setSummaryModel] = useState("");
  const [agentRunner, setAgentRunner] = useState("");
  const [agentModel, setAgentModel] = useState("");
  const [maxTurns, setMaxTurns] = useState("");
  const [thinkingBudget, setThinkingBudget] = useState("");
  const [maxUsdPerRun, setMaxUsdPerRun] = useState("");
  const [ceilingUsd, setCeilingUsd] = useState("");
  const [maxIterations, setMaxIterations] = useState("");
  const [autofixSeverity, setAutofixSeverity] = useState("high");
  const [autofixCi, setAutofixCi] = useState(true);

  const installedParam = searchParams.get("installation_id");
  const setupAction = searchParams.get("setup_action");

  const load = useCallback(async () => {
    if (!selectedId) return;
    setError(null);
    try {
      const [ov, sec] = await Promise.all([
        api.overview(selectedId),
        api.listSecrets(selectedId),
      ]);
      setOverview(ov);
      setSecrets(sec.secrets);
      setReviewMode(ov.effective.review_mode);
      setReviewModel(ov.effective.review_model);
      setSummaryModel(ov.effective.summary_model);
      setAgentRunner(ov.effective.agent_runner);
      setAgentModel(ov.effective.agent_model);
      setMaxTurns(String(ov.effective.agent_max_turns));
      setThinkingBudget(
        ov.effective.agent_thinking_budget != null
          ? String(ov.effective.agent_thinking_budget)
          : ""
      );
      setMaxUsdPerRun(String(ov.effective.task_max_usd_per_run));
      setCeilingUsd(String(ov.effective.spend_ceiling_usd));
      setMaxIterations(String(ov.effective.task_max_iterations));
      setAutofixSeverity(ov.effective.task_autofix_min_severity);
      setAutofixCi(ov.effective.task_autofix_ci);
    } catch (err: any) {
      setError(err?.message || "Failed to load settings");
    }
  }, [selectedId]);

  useEffect(() => {
    void load();
  }, [load]);

  async function toggleRepoTask(repo: RepositoryInfo) {
    if (!selectedId || !overview) return;
    setSaving(true);
    setError(null);
    try {
      const current = overview.effective.task_enabled_repos;
      let next: string[];
      if (current.includes("*")) {
        next = overview.repositories
          .filter((r) => r.full_name !== repo.full_name)
          .map((r) => r.full_name);
      } else if (repo.task_enabled) {
        next = current.filter((n) => n !== repo.full_name);
      } else {
        next = [...current, repo.full_name];
      }
      await api.patchSettings(selectedId, { task: { enabled_repos: next } });
      await load();
      setNotice(`Updated task enablement for ${repo.full_name}`);
    } catch (err: any) {
      setError(err?.message || "Failed to update repository");
    } finally {
      setSaving(false);
    }
  }

  function startEditRepo(repo: RepositoryInfo) {
    if (editingRepo === repo.full_name) {
      setEditingRepo(null);
      return;
    }
    setEditingRepo(repo.full_name);
    setRepoDraft({ ...repo.overrides });
  }

  async function saveRepoOverrides(fullName: string) {
    if (!selectedId) return;
    setSaving(true);
    setError(null);
    try {
      const payload: Record<string, any> = {
        review_mode: repoDraft.review_mode || null,
        review_model: repoDraft.review_model || null,
        summary_model: repoDraft.summary_model || null,
        agent_runner: repoDraft.agent_runner || null,
        agent_model: repoDraft.agent_model || null,
        agent_max_turns: repoDraft.agent_max_turns ? Number(repoDraft.agent_max_turns) : null,
        thinking_budget:
          repoDraft.thinking_budget !== undefined &&
          repoDraft.thinking_budget !== null &&
          String(repoDraft.thinking_budget) !== ""
            ? Number(repoDraft.thinking_budget)
            : null,
        max_usd_per_run: repoDraft.max_usd_per_run ? Number(repoDraft.max_usd_per_run) : null,
      };
      await api.patchSettings(selectedId, { repos: { [fullName]: payload } });
      setEditingRepo(null);
      await load();
      setNotice(`Saved model tiering overrides for ${fullName}`);
    } catch (err: any) {
      setError(err?.message || "Failed to save repo overrides");
    } finally {
      setSaving(false);
    }
  }

  async function saveDefaults(e: React.FormEvent) {
    e.preventDefault();
    if (!selectedId) return;
    setSaving(true);
    setError(null);
    setNotice(null);
    try {
      await api.patchSettings(selectedId, {
        review: { mode: reviewMode, model: reviewModel },
        summary: { model: summaryModel },
        agent: {
          runner: agentRunner,
          model: agentModel,
          max_turns: Number(maxTurns),
          thinking_budget: thinkingBudget.trim() !== "" ? Number(thinkingBudget) : null,
        },
        task: {
          max_usd_per_run: Number(maxUsdPerRun),
          max_iterations: Number(maxIterations),
          autofix_min_severity: autofixSeverity,
          autofix_ci: autofixCi,
        },
        spend: { ceiling_usd: Number(ceilingUsd) },
      });
      await load();
      setNotice("Saved installation settings.");
    } catch (err: any) {
      setError(err?.message || "Failed to save settings");
    } finally {
      setSaving(false);
    }
  }

  async function saveSecret(provider: ProviderSecret["provider"]) {
    if (!selectedId) return;
    const val = (secretInputs[provider] || "").trim();
    if (!val) return;
    setSaving(true);
    setError(null);
    try {
      await api.putSecret(selectedId, provider, val);
      setSecretInputs((p) => ({ ...p, [provider]: "" }));
      await load();
      setNotice(`Saved encrypted ${provider} BYOK key.`);
    } catch (err: any) {
      setError(err?.message || `Failed to save ${provider} key`);
    } finally {
      setSaving(false);
    }
  }

  async function removeSecret(provider: ProviderSecret["provider"]) {
    if (!selectedId) return;
    setSaving(true);
    setError(null);
    try {
      await api.deleteSecret(selectedId, provider);
      await load();
      setNotice(`Removed ${provider} BYOK key.`);
    } catch (err: any) {
      setError(err?.message || `Failed to delete ${provider} key`);
    } finally {
      setSaving(false);
    }
  }

  const models = config?.available_models ?? [];
  const runners = config?.available_runners ?? ["gemini", "claude-code", "codex"];

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-semibold text-zinc-100">Onboarding & Settings</h1>
          <p className="text-xs text-zinc-400">
            Install the GitHub App, enable repositories, configure per-repo model tiering, and
            manage BYOK keys
          </p>
        </div>
        {me?.install_url && (
          <div className="flex items-center gap-2">
            {me.user?.auth_kind === "github" && (
              <button
                onClick={() => void refreshInstallations()}
                className="rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-2 text-xs font-medium text-zinc-200 hover:bg-zinc-800"
              >
                Sync Installations
              </button>
            )}
            <a
              href={me.install_url}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-emerald-500"
            >
              Install GitHub App
              <ExternalLink className="h-3.5 w-3.5" />
            </a>
          </div>
        )}
      </div>

      {installedParam && (
        <div className="flex items-center gap-2.5 rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-4 py-3 text-xs text-emerald-200">
          <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-400" />
          <span>
            GitHub App installation <code className="font-mono">#{installedParam}</code> (
            {setupAction || "install"}) detected. Enable your repositories below.
          </span>
        </div>
      )}

      {notice && (
        <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-4 py-2 text-xs text-emerald-300">
          {notice}
        </div>
      )}
      {error && (
        <div className="rounded-lg border border-rose-500/30 bg-rose-500/10 px-4 py-2 text-xs text-rose-300">
          {error}
        </div>
      )}

      {/* Appearance & Theme */}
      <div className="rounded-xl border border-zinc-800 bg-zinc-900 p-5">
        <div className="mb-3">
          <h2 className="text-sm font-semibold text-zinc-100">Appearance & Theme</h2>
          <p className="text-xs text-zinc-400">
            Choose a portal color theme (saved locally in this browser)
          </p>
        </div>
        <ThemeSwitcher variant="grid" />
      </div>

      {!selectedId || !overview ? (
        <EmptyState
          title="No installation selected"
          description="Install the GitHub App and wait for the installation webhook, then configure repositories here."
        />
      ) : (
        <>
          {/* Repository Checklist & Per-Repo Tiering */}
          <div className="rounded-xl border border-zinc-800 bg-zinc-900">
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-zinc-800 px-5 py-3.5">
              <div>
                <h2 className="text-sm font-semibold text-zinc-100">
                  Repositories & Per-Repo Model Tiering ({overview.repositories.length})
                </h2>
                <p className="text-xs text-zinc-400">
                  Toggle Task Orchestrator execution and optionally override review/coding models per
                  repository
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <input
                  type="text"
                  value={repoQuery}
                  onChange={(e) => setRepoQuery(e.target.value)}
                  placeholder="Filter repositories..."
                  className="rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-1 text-xs text-zinc-100 placeholder-zinc-500 focus:border-emerald-500 focus:outline-none"
                />
                <label className="flex items-center gap-1.5 text-xs text-zinc-300">
                  <input
                    type="checkbox"
                    checked={onlyEnabledRepos}
                    onChange={(e) => setOnlyEnabledRepos(e.target.checked)}
                    className="h-3.5 w-3.5 rounded border-zinc-600 bg-zinc-950 text-emerald-500"
                  />
                  Tasks enabled only
                </label>
              </div>
            </div>
            <div className="max-h-[32rem] divide-y divide-zinc-800 overflow-y-auto">
              {overview.repositories.filter((r) => {
                if (onlyEnabledRepos && !r.task_enabled) return false;
                if (
                  repoQuery.trim() &&
                  !r.full_name.toLowerCase().includes(repoQuery.trim().toLowerCase())
                ) {
                  return false;
                }
                return true;
              }).length === 0 ? (
                <div className="px-5 py-8 text-center text-xs text-zinc-500">
                  No repositories match the current filter.
                </div>
              ) : (
                overview.repositories
                  .filter((r) => {
                    if (onlyEnabledRepos && !r.task_enabled) return false;
                    if (
                      repoQuery.trim() &&
                      !r.full_name.toLowerCase().includes(repoQuery.trim().toLowerCase())
                    ) {
                      return false;
                    }
                    return true;
                  })
                  .map((repo) => {
                  const hasOverrides = Object.keys(repo.overrides || {}).length > 0;
                  return (
                    <div key={repo.id} className="px-5 py-3.5">
                      <div className="flex flex-wrap items-center justify-between gap-3">
                        <div className="flex items-center gap-3">
                          <input
                            type="checkbox"
                            checked={repo.task_enabled}
                            disabled={saving}
                            onChange={() => void toggleRepoTask(repo)}
                            className="h-4 w-4 rounded border-zinc-600 bg-zinc-950 text-emerald-500 focus:ring-emerald-500"
                          />
                          <div>
                            <div className="flex items-center gap-2">
                              <span className="font-mono text-xs font-semibold text-zinc-100">
                                {repo.full_name}
                              </span>
                              <StatusBadge status={repo.embedding_status} />
                              {hasOverrides && (
                                <span className="rounded bg-sky-500/15 px-1.5 py-0.5 text-[10px] font-medium text-sky-300">
                                  Custom tiering
                                </span>
                              )}
                            </div>
                            <div className="text-[11px] text-zinc-400">
                              Branch: {repo.default_branch} · {repo.indexed_files} files indexed
                            </div>
                          </div>
                        </div>

                        <button
                          onClick={() => startEditRepo(repo)}
                          className="rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-1.5 text-xs font-medium text-zinc-200 hover:bg-zinc-800"
                        >
                          {editingRepo === repo.full_name ? "Close" : "Tiering & Caps"}
                        </button>
                      </div>

                      {editingRepo === repo.full_name && (
                        <div className="mt-4 grid grid-cols-1 gap-3 rounded-lg border border-zinc-800 bg-zinc-950 p-4 sm:grid-cols-2 lg:grid-cols-4">
                          <label className="space-y-1 text-xs">
                            <span className="text-zinc-400">Review mode</span>
                            <select
                              value={repoDraft.review_mode ?? ""}
                              onChange={(e) =>
                                setRepoDraft((d) => ({
                                  ...d,
                                  review_mode: (e.target.value || null) as any,
                                }))
                              }
                              className="w-full rounded border border-zinc-700 bg-zinc-900 px-2 py-1.5 text-xs"
                            >
                              <option value="">Inherit ({overview.effective.review_mode})</option>
                              <option value="shadow">shadow</option>
                              <option value="live">live</option>
                            </select>
                          </label>
                          <label className="space-y-1 text-xs">
                            <span className="text-zinc-400">Review model</span>
                            <select
                              value={repoDraft.review_model ?? ""}
                              onChange={(e) =>
                                setRepoDraft((d) => ({
                                  ...d,
                                  review_model: e.target.value || null,
                                }))
                              }
                              className="w-full rounded border border-zinc-700 bg-zinc-900 px-2 py-1.5 text-xs"
                            >
                              <option value="">Inherit ({overview.effective.review_model})</option>
                              {models.map((m) => (
                                <option key={m} value={m}>
                                  {m}
                                </option>
                              ))}
                            </select>
                          </label>
                          <label className="space-y-1 text-xs">
                            <span className="text-zinc-400">Coding runner</span>
                            <select
                              value={repoDraft.agent_runner ?? ""}
                              onChange={(e) =>
                                setRepoDraft((d) => ({
                                  ...d,
                                  agent_runner: e.target.value || null,
                                }))
                              }
                              className="w-full rounded border border-zinc-700 bg-zinc-900 px-2 py-1.5 text-xs"
                            >
                              <option value="">Inherit ({overview.effective.agent_runner})</option>
                              {runners.map((r) => (
                                <option key={r} value={r}>
                                  {r}
                                </option>
                              ))}
                            </select>
                          </label>
                          <label className="space-y-1 text-xs">
                            <span className="text-zinc-400">Coding model</span>
                            <select
                              value={repoDraft.agent_model ?? ""}
                              onChange={(e) =>
                                setRepoDraft((d) => ({
                                  ...d,
                                  agent_model: e.target.value || null,
                                }))
                              }
                              className="w-full rounded border border-zinc-700 bg-zinc-900 px-2 py-1.5 text-xs"
                            >
                              <option value="">Inherit ({overview.effective.agent_model})</option>
                              {models.map((m) => (
                                <option key={m} value={m}>
                                  {m}
                                </option>
                              ))}
                            </select>
                          </label>
                          <label className="space-y-1 text-xs">
                            <span className="text-zinc-400">Max turns</span>
                            <input
                              type="number"
                              min={1}
                              max={500}
                              placeholder={String(overview.effective.agent_max_turns)}
                              value={repoDraft.agent_max_turns ?? ""}
                              onChange={(e) =>
                                setRepoDraft((d) => ({
                                  ...d,
                                  agent_max_turns: e.target.value ? Number(e.target.value) : null,
                                }))
                              }
                              className="w-full rounded border border-zinc-700 bg-zinc-900 px-2 py-1.5 text-xs"
                            />
                          </label>
                          <label className="space-y-1 text-xs">
                            <span className="text-zinc-400">Thinking budget</span>
                            <input
                              type="number"
                              min={0}
                              max={64000}
                              placeholder="unbounded"
                              value={repoDraft.thinking_budget ?? ""}
                              onChange={(e) =>
                                setRepoDraft((d) => ({
                                  ...d,
                                  thinking_budget:
                                    e.target.value !== "" ? Number(e.target.value) : null,
                                }))
                              }
                              className="w-full rounded border border-zinc-700 bg-zinc-900 px-2 py-1.5 text-xs"
                            />
                          </label>
                          <label className="space-y-1 text-xs">
                            <span className="text-zinc-400">Max USD / run</span>
                            <input
                              type="number"
                              step="0.25"
                              min={0.1}
                              placeholder={String(overview.effective.task_max_usd_per_run)}
                              value={repoDraft.max_usd_per_run ?? ""}
                              onChange={(e) =>
                                setRepoDraft((d) => ({
                                  ...d,
                                  max_usd_per_run: e.target.value || null,
                                }))
                              }
                              className="w-full rounded border border-zinc-700 bg-zinc-900 px-2 py-1.5 text-xs"
                            />
                          </label>
                          <div className="flex items-end justify-end gap-2">
                            <button
                              type="button"
                              onClick={() => void saveRepoOverrides(repo.full_name)}
                              disabled={saving}
                              className="inline-flex items-center gap-1 rounded bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-500"
                            >
                              <Save className="h-3.5 w-3.5" />
                              Save Repo
                            </button>
                          </div>
                        </div>
                      )}
                    </div>
                  );
                })
              )}
            </div>
          </div>

          {/* Installation Defaults */}
          <form
            onSubmit={saveDefaults}
            className="rounded-xl border border-zinc-800 bg-zinc-900 p-5"
          >
            <div className="mb-4 flex items-center justify-between">
              <div>
                <h2 className="text-sm font-semibold text-zinc-100">
                  Installation Defaults & Spend Ceilings
                </h2>
                <p className="text-xs text-zinc-400">
                  Applied to all repositories unless overridden above
                </p>
              </div>
              <button
                type="submit"
                disabled={saving}
                className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-4 py-2 text-xs font-semibold text-white hover:bg-emerald-500 disabled:opacity-50"
              >
                <Save className="h-3.5 w-3.5" />
                Save Defaults
              </button>
            </div>

            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
              <label className="space-y-1 text-xs">
                <span className="text-zinc-400">Review Mode</span>
                <select
                  value={reviewMode}
                  onChange={(e) => setReviewMode(e.target.value)}
                  className="w-full rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-2 text-xs"
                >
                  <option value="shadow">shadow (record only)</option>
                  <option value="live">live (post to GitHub)</option>
                </select>
              </label>

              <label className="space-y-1 text-xs">
                <span className="text-zinc-400">Review Model</span>
                <select
                  value={reviewModel}
                  onChange={(e) => setReviewModel(e.target.value)}
                  className="w-full rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-2 text-xs"
                >
                  {models.map((m) => (
                    <option key={m} value={m}>
                      {m}
                    </option>
                  ))}
                </select>
              </label>

              <label className="space-y-1 text-xs">
                <span className="text-zinc-400">Summary / Wiki Model</span>
                <select
                  value={summaryModel}
                  onChange={(e) => setSummaryModel(e.target.value)}
                  className="w-full rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-2 text-xs"
                >
                  {models.map((m) => (
                    <option key={m} value={m}>
                      {m}
                    </option>
                  ))}
                </select>
              </label>

              <label className="space-y-1 text-xs">
                <span className="text-zinc-400">Coding Runner</span>
                <select
                  value={agentRunner}
                  onChange={(e) => setAgentRunner(e.target.value)}
                  className="w-full rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-2 text-xs"
                >
                  {runners.map((r) => (
                    <option key={r} value={r}>
                      {r}
                    </option>
                  ))}
                </select>
              </label>

              <label className="space-y-1 text-xs">
                <span className="text-zinc-400">Coding Model</span>
                <select
                  value={agentModel}
                  onChange={(e) => setAgentModel(e.target.value)}
                  className="w-full rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-2 text-xs"
                >
                  {models.map((m) => (
                    <option key={m} value={m}>
                      {m}
                    </option>
                  ))}
                </select>
              </label>

              <label className="space-y-1 text-xs">
                <span className="text-zinc-400">Max Turns</span>
                <input
                  type="number"
                  min={1}
                  max={500}
                  value={maxTurns}
                  onChange={(e) => setMaxTurns(e.target.value)}
                  className="w-full rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-2 font-mono text-xs"
                />
              </label>

              <label className="space-y-1 text-xs">
                <span className="text-zinc-400">Thinking Token Cap</span>
                <input
                  type="number"
                  min={0}
                  max={64000}
                  placeholder="Optional cap"
                  value={thinkingBudget}
                  onChange={(e) => setThinkingBudget(e.target.value)}
                  className="w-full rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-2 font-mono text-xs"
                />
              </label>

              <label className="space-y-1 text-xs">
                <span className="text-zinc-400">Max USD / Run</span>
                <input
                  type="number"
                  step="0.25"
                  min={0.1}
                  value={maxUsdPerRun}
                  onChange={(e) => setMaxUsdPerRun(e.target.value)}
                  className="w-full rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-2 font-mono text-xs"
                />
              </label>

              <label className="space-y-1 text-xs">
                <span className="text-zinc-400">Monthly Spend Ceiling (USD)</span>
                <input
                  type="number"
                  step="1"
                  min={0}
                  value={ceilingUsd}
                  onChange={(e) => setCeilingUsd(e.target.value)}
                  className="w-full rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-2 font-mono text-xs"
                />
              </label>

              <label className="space-y-1 text-xs">
                <span className="text-zinc-400">Max Iterations</span>
                <input
                  type="number"
                  min={1}
                  max={5}
                  value={maxIterations}
                  onChange={(e) => setMaxIterations(e.target.value)}
                  className="w-full rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-2 font-mono text-xs"
                />
              </label>

              <label className="space-y-1 text-xs">
                <span className="text-zinc-400">Autofix Min Severity</span>
                <select
                  value={autofixSeverity}
                  onChange={(e) => setAutofixSeverity(e.target.value)}
                  className="w-full rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-2 text-xs"
                >
                  <option value="low">low</option>
                  <option value="medium">medium</option>
                  <option value="high">high</option>
                  <option value="critical">critical</option>
                </select>
              </label>

              <label className="flex items-center gap-2 pt-5 text-xs text-zinc-300">
                <input
                  type="checkbox"
                  checked={autofixCi}
                  onChange={(e) => setAutofixCi(e.target.checked)}
                  className="h-4 w-4 rounded border-zinc-600 bg-zinc-950 text-emerald-500"
                />
                Auto-iterate on CI failure
              </label>
            </div>
          </form>

          {/* BYOK Keys */}
          <div className="rounded-xl border border-zinc-800 bg-zinc-900 p-5">
            <div className="mb-4">
              <h2 className="text-sm font-semibold text-zinc-100">
                BYOK Provider API Keys (Encrypted at Rest)
              </h2>
              <p className="text-xs text-zinc-400">
                Optional installation-level keys injected by the LLM gateway instead of deployment
                defaults. Keys are encrypted with AES-256-GCM and never returned.
              </p>
            </div>

            <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
              {secrets.map((s) => (
                <div
                  key={s.provider}
                  className="rounded-lg border border-zinc-800 bg-zinc-950/70 p-4"
                >
                  <div className="flex items-center justify-between">
                    <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-zinc-200">
                      <KeyRound className="h-3.5 w-3.5 text-zinc-400" />
                      {s.provider}
                    </div>
                    <StatusBadge status={s.configured ? "active" : "not_configured"} />
                  </div>
                  <div className="mt-2 font-mono text-xs text-zinc-400">
                    {s.configured ? `Stored (${s.hint}) · by ${s.updated_by}` : "Using host key"}
                  </div>
                  <div className="mt-3 flex gap-2">
                    <input
                      type="password"
                      value={secretInputs[s.provider] || ""}
                      onChange={(e) =>
                        setSecretInputs((p) => ({ ...p, [s.provider]: e.target.value }))
                      }
                      placeholder={s.configured ? "Rotate key..." : "Paste API key..."}
                      className="min-w-0 flex-1 rounded border border-zinc-700 bg-zinc-900 px-2.5 py-1.5 font-mono text-xs text-zinc-100 placeholder-zinc-600 focus:border-emerald-500 focus:outline-none"
                    />
                    <button
                      type="button"
                      onClick={() => void saveSecret(s.provider)}
                      disabled={saving || !(secretInputs[s.provider] || "").trim()}
                      className="rounded bg-zinc-800 px-2.5 py-1.5 text-xs font-medium text-zinc-100 hover:bg-zinc-700 disabled:opacity-40"
                    >
                      Save
                    </button>
                    {s.configured && (
                      <button
                        type="button"
                        onClick={() => void removeSecret(s.provider)}
                        disabled={saving}
                        className="rounded border border-rose-500/30 bg-rose-500/10 p-1.5 text-rose-300 hover:bg-rose-500/20"
                        title="Remove BYOK key"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    )}
                  </div>
                </div>
              ))}
            </div>
          </div>
        </>
      )}
    </div>
  );
}
