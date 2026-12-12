import React, { useCallback, useEffect, useState } from "react";
import { ArrowUpRight, Ban, Plus, XCircle } from "lucide-react";
import { api, RepositoryInfo, WikiCandidates, WikiRule } from "../api/client";
import { EmptyState } from "../components/EmptyState";
import { Pagination } from "../components/Pagination";
import { StatusBadge } from "../components/StatusBadge";
import { useAuth } from "../context/AuthContext";

const PAGE_SIZE = 100;

export function WikiRulesPage() {
  const { selectedId } = useAuth();
  const [tab, setTab] = useState<"rules" | "candidates">("rules");
  const [rules, setRules] = useState<WikiRule[]>([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [candidates, setCandidates] = useState<WikiCandidates>({ conflicts: [], promotions: [] });
  const [repos, setRepos] = useState<RepositoryInfo[]>([]);
  const [statusFilter, setStatusFilter] = useState("active");
  const [repoFilter, setRepoFilter] = useState<string>("");
  const [flaggedOnly, setFlaggedOnly] = useState(false);
  const [searchInput, setSearchInput] = useState("");
  const [debouncedQ, setDebouncedQ] = useState("");

  // Seed rule form
  const [seedRepoId, setSeedRepoId] = useState<string>("");
  const [seedCategory, setSeedCategory] = useState("architecture");
  const [seedDesc, setSeedDesc] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const t = setTimeout(() => {
      setDebouncedQ(searchInput);
      setOffset(0);
    }, 250);
    return () => clearTimeout(t);
  }, [searchInput]);

  const load = useCallback(async () => {
    if (!selectedId) return;
    setError(null);
    try {
      const [ov, ruleRes, candRes] = await Promise.all([
        api.overview(selectedId),
        api.listWikiRules(selectedId, {
          status: statusFilter,
          repo_id: repoFilter ? Number(repoFilter) : undefined,
          flagged: flaggedOnly,
          q: debouncedQ || undefined,
          offset,
          limit: PAGE_SIZE,
        }),
        api.listWikiCandidates(selectedId),
      ]);
      setRepos(ov.repositories);
      setRules(ruleRes.rules);
      setTotal(ruleRes.total);
      setCandidates(candRes);
    } catch (err: any) {
      setError(err?.message || "Failed to load wiki governance");
    }
  }, [selectedId, statusFilter, repoFilter, flaggedOnly, debouncedQ, offset]);

  useEffect(() => {
    void load();
  }, [load]);

  async function onSeed(e: React.FormEvent) {
    e.preventDefault();
    if (!selectedId || !seedDesc.trim()) return;
    setBusy(true);
    setError(null);
    try {
      await api.seedWikiRule(selectedId, {
        repo_id: seedRepoId ? Number(seedRepoId) : null,
        topic_category: seedCategory.trim() || "style",
        rule_description: seedDesc.trim(),
      });
      setSeedDesc("");
      await load();
    } catch (err: any) {
      setError(err?.message || "Failed to seed rule");
    } finally {
      setBusy(false);
    }
  }

  async function onPatchRule(ruleId: number, action: "deprecate" | "promote") {
    if (!selectedId) return;
    setBusy(true);
    try {
      await api.patchWikiRule(selectedId, ruleId, action);
      await load();
    } catch (err: any) {
      setError(err?.message || `Failed to ${action} rule`);
    } finally {
      setBusy(false);
    }
  }

  async function onDismissConflict(id: number) {
    if (!selectedId) return;
    setBusy(true);
    try {
      await api.dismissWikiCandidate(selectedId, id);
      await load();
    } catch (err: any) {
      setError(err?.message || "Failed to dismiss conflict");
    } finally {
      setBusy(false);
    }
  }

  if (!selectedId) {
    return (
      <EmptyState
        title="No installation selected"
        description="Select an installation in the sidebar to inspect and govern extracted wiki conventions."
      />
    );
  }

  const candidateCount = candidates.conflicts.length + candidates.promotions.length;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-semibold text-zinc-100">Wiki Governance</h1>
          <p className="text-xs text-zinc-400">
            Review extracted team conventions, promote repo rules org-wide, or seed manual
            guardrails
          </p>
        </div>

        <div className="flex rounded-lg border border-zinc-800 bg-zinc-900 p-1 text-xs">
          <button
            onClick={() => setTab("rules")}
            className={`rounded-md px-3 py-1.5 font-medium ${
              tab === "rules" ? "bg-zinc-800 text-zinc-100" : "text-zinc-400"
            }`}
          >
            Rules ({total})
          </button>
          <button
            onClick={() => setTab("candidates")}
            className={`rounded-md px-3 py-1.5 font-medium ${
              tab === "candidates" ? "bg-zinc-800 text-zinc-100" : "text-zinc-400"
            }`}
          >
            Candidates ({candidateCount})
          </button>
        </div>
      </div>

      {error && (
        <div className="rounded-lg border border-rose-500/30 bg-rose-500/10 px-4 py-2 text-xs text-rose-300">
          {error}
        </div>
      )}

      {tab === "rules" ? (
        <div className="space-y-5">
          {/* Seed Rule Form */}
          <form
            onSubmit={onSeed}
            className="grid grid-cols-1 gap-3 rounded-xl border border-zinc-800 bg-zinc-900 p-4 md:grid-cols-12"
          >
            <select
              value={seedRepoId}
              onChange={(e) => setSeedRepoId(e.target.value)}
              className="rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-2 text-xs md:col-span-3"
            >
              <option value="">Org-wide rule</option>
              {repos.map((r) => (
                <option key={r.id} value={r.id}>
                  {r.full_name}
                </option>
              ))}
            </select>
            <input
              type="text"
              value={seedCategory}
              onChange={(e) => setSeedCategory(e.target.value)}
              placeholder="Topic category"
              className="rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-2 text-xs md:col-span-2"
            />
            <input
              type="text"
              required
              maxLength={280}
              value={seedDesc}
              onChange={(e) => setSeedDesc(e.target.value)}
              placeholder="Rule description (max 280 chars)..."
              className="rounded-lg border border-zinc-700 bg-zinc-950 px-3 py-2 text-xs md:col-span-5"
            />
            <button
              type="submit"
              disabled={busy || !seedDesc.trim()}
              className="inline-flex items-center justify-center gap-1.5 rounded-lg bg-emerald-600 px-3 py-2 text-xs font-semibold text-white hover:bg-emerald-500 disabled:opacity-50 md:col-span-2"
            >
              <Plus className="h-3.5 w-3.5" />
              Seed Rule
            </button>
          </form>

          {/* Filters */}
          <div className="flex flex-wrap items-center gap-3">
            <input
              type="text"
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              placeholder="Search rule or topic..."
              className="w-56 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs text-zinc-100 placeholder-zinc-500 focus:border-emerald-500 focus:outline-none"
            />
            <select
              value={statusFilter}
              onChange={(e) => {
                setStatusFilter(e.target.value);
                setOffset(0);
              }}
              className="rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs"
            >
              <option value="active">active</option>
              <option value="deprecated">deprecated</option>
              <option value="superseded">superseded</option>
              <option value="all">all statuses</option>
            </select>
            <select
              value={repoFilter}
              onChange={(e) => {
                setRepoFilter(e.target.value);
                setOffset(0);
              }}
              className="rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs"
            >
              <option value="">All scopes</option>
              {repos.map((r) => (
                <option key={r.id} value={r.id}>
                  {r.full_name}
                </option>
              ))}
            </select>
            <label className="flex items-center gap-2 text-xs text-zinc-300">
              <input
                type="checkbox"
                checked={flaggedOnly}
                onChange={(e) => {
                  setFlaggedOnly(e.target.checked);
                  setOffset(0);
                }}
                className="h-3.5 w-3.5 rounded border-zinc-600 bg-zinc-950 text-emerald-500"
              />
              Flagged manual rules only
            </label>
          </div>

          {/* Rules List */}
          <div className="space-y-3">
            {rules.length === 0 ? (
              <EmptyState
                title="No wiki rules match"
                description="Seed a manual team rule above or merge PRs so the Wiki Agent extracts conventions automatically."
              />
            ) : (
              rules.map((r) => (
                <div
                  key={r.id}
                  className="flex flex-wrap items-center justify-between gap-4 rounded-xl border border-zinc-800 bg-zinc-900 p-4"
                >
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <StatusBadge status={r.status} />
                      <span className="rounded bg-zinc-800 px-2 py-0.5 font-mono text-[11px] text-zinc-200">
                        {r.repo_full_name || "org-wide"}
                      </span>
                      <span className="rounded bg-zinc-800/80 px-2 py-0.5 text-[11px] text-zinc-300">
                        {r.topic_category}
                      </span>
                      <span className="font-mono text-[11px] text-zinc-400">
                        {r.source_type} · conf {Number(r.confidence).toFixed(2)} · x
                        {r.reinforcement_count}
                      </span>
                      {r.injected && (
                        <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10px] text-emerald-300">
                          injected
                        </span>
                      )}
                    </div>
                    <p className="text-sm text-zinc-100">{r.rule_description}</p>
                  </div>

                  {r.status === "active" && (
                    <div className="flex shrink-0 items-center gap-2">
                      {r.repo_id != null && (
                        <button
                          onClick={() => void onPatchRule(r.id, "promote")}
                          disabled={busy}
                          className="inline-flex items-center gap-1 rounded-lg border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-1.5 text-xs font-medium text-emerald-300 hover:bg-emerald-500/25"
                        >
                          <ArrowUpRight className="h-3.5 w-3.5" />
                          Promote to Org
                        </button>
                      )}
                      <button
                        onClick={() => void onPatchRule(r.id, "deprecate")}
                        disabled={busy}
                        className="inline-flex items-center gap-1 rounded-lg border border-rose-500/30 bg-rose-500/10 px-2.5 py-1.5 text-xs font-medium text-rose-300 hover:bg-rose-500/20"
                      >
                        <Ban className="h-3.5 w-3.5" />
                        Deprecate
                      </button>
                    </div>
                  )}
                </div>
              ))
            )}
          </div>
          <Pagination
            total={total}
            offset={offset}
            limit={PAGE_SIZE}
            count={rules.length}
            onPageChange={setOffset}
          />
        </div>
      ) : (
        <div className="space-y-6">
          <div className="rounded-xl border border-zinc-800 bg-zinc-900 p-5">
            <h2 className="text-sm font-semibold text-zinc-100">Conflict Candidates</h2>
            <p className="text-xs text-zinc-400">
              Repo rules that appear to contradict an active org-wide rule
            </p>
            <div className="mt-4 space-y-3">
              {candidates.conflicts.length === 0 ? (
                <p className="text-xs text-zinc-500">No open conflicts.</p>
              ) : (
                candidates.conflicts.map((c) => (
                  <div
                    key={c.id}
                    className="flex flex-wrap items-center justify-between gap-4 rounded-lg border border-zinc-800 bg-zinc-950/70 p-4"
                  >
                    <div className="space-y-1 text-xs">
                      <div className="font-mono text-zinc-400">
                        {c.repo_full_name || `repo ${c.repo_id}`} · {c.topic_category}
                      </div>
                      <div className="text-sm text-zinc-100">{c.rule_description}</div>
                      {c.org_rule_description && (
                        <div className="text-zinc-400">
                          Conflicts with org rule #{c.org_rule_id}: {c.org_rule_description}
                        </div>
                      )}
                    </div>
                    <button
                      onClick={() => void onDismissConflict(c.id)}
                      disabled={busy}
                      className="inline-flex items-center gap-1 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs text-zinc-200 hover:bg-zinc-800"
                    >
                      <XCircle className="h-3.5 w-3.5" />
                      Dismiss
                    </button>
                  </div>
                ))
              )}
            </div>
          </div>

          <div className="rounded-xl border border-zinc-800 bg-zinc-900 p-5">
            <h2 className="text-sm font-semibold text-zinc-100">Org Promotion Candidates</h2>
            <p className="text-xs text-zinc-400">
              Equivalent rules learned independently across 2 or more repositories
            </p>
            <div className="mt-4 space-y-3">
              {candidates.promotions.length === 0 ? (
                <p className="text-xs text-zinc-500">No promotion candidates yet.</p>
              ) : (
                candidates.promotions.map((p, idx) => (
                  <div
                    key={idx}
                    className="flex flex-wrap items-center justify-between gap-4 rounded-lg border border-zinc-800 bg-zinc-950/70 p-4"
                  >
                    <div className="space-y-1 text-xs">
                      <div className="font-mono text-zinc-400">
                        {p.topic_category} · {p.repos.length} repositories
                      </div>
                      <div className="text-sm text-zinc-100">{p.rule_description}</div>
                    </div>
                    {p.rule_ids[0] != null && (
                      <button
                        onClick={() => void onPatchRule(p.rule_ids[0], "promote")}
                        disabled={busy}
                        className="inline-flex items-center gap-1 rounded-lg border border-emerald-500/40 bg-emerald-500/15 px-3 py-1.5 text-xs font-medium text-emerald-300 hover:bg-emerald-500/25"
                      >
                        <ArrowUpRight className="h-3.5 w-3.5" />
                        Promote to Org
                      </button>
                    )}
                  </div>
                ))
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
