import { useCallback, useEffect, useState } from "react";
import { RefreshCw, RotateCcw } from "lucide-react";
import {
  api,
  fmtNum,
  fmtPct,
  fmtRelative,
  fmtUsd,
  InstallationOverview,
} from "../api/client";
import { EmptyState } from "../components/EmptyState";
import { StatusBadge } from "../components/StatusBadge";
import { TokenBreakdownBar } from "../components/TokenBreakdownBar";
import { useAuth } from "../context/AuthContext";

export function DashboardPage() {
  const { selectedId } = useAuth();
  const [data, setData] = useState<InstallationOverview | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busyKey, setBusyKey] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!selectedId) {
      setData(null);
      return;
    }
    setLoading(true);
    setError(null);
    try {
      setData(await api.overview(selectedId));
    } catch (err: any) {
      setError(err?.message || "Failed to load overview");
    } finally {
      setLoading(false);
    }
  }, [selectedId]);

  useEffect(() => {
    void load();
  }, [load]);

  async function onReindex(repoId: number) {
    if (!selectedId) return;
    setBusyKey(`repo:${repoId}`);
    try {
      await api.reindexRepo(selectedId, repoId);
      await load();
    } catch (err: any) {
      setError(err?.message || "Failed to trigger re-index");
    } finally {
      setBusyKey(null);
    }
  }

  async function onRetryJob(jobId: number) {
    if (!selectedId) return;
    setBusyKey(`job:${jobId}`);
    try {
      await api.retryJob(selectedId, jobId);
      await load();
    } catch (err: any) {
      setError(err?.message || "Failed to retry job");
    } finally {
      setBusyKey(null);
    }
  }

  if (!selectedId) {
    return (
      <EmptyState
        title="No installation selected"
        description="Install the pg-swe-harness GitHub App on an organization or repository to see spend, live runs, and index health."
      />
    );
  }

  if (loading && !data) {
    return <div className="text-sm text-zinc-400">Loading installation overview...</div>;
  }

  if (!data) {
    return (
      <div className="rounded-xl border border-rose-500/30 bg-rose-500/10 p-4 text-sm text-rose-300">
        {error || "Unable to load installation overview"}
      </div>
    );
  }

  const spendVal = Number(data.spend.spend_usd);
  const ceilVal = Math.max(0.01, Number(data.spend.ceiling_usd));
  const spendPct = Math.min(100, (spendVal / ceilVal) * 100);
  const spendColor =
    spendPct >= 95 ? "bg-rose-500" : spendPct >= 75 ? "bg-amber-500" : "bg-emerald-500";

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-semibold text-zinc-100">
            {data.installation.account_login}
          </h1>
          <p className="text-xs text-zinc-400">
            Monthly spend, token telemetry, code index status, and queue health
          </p>
        </div>
        <button
          onClick={() => void load()}
          className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs font-medium text-zinc-200 hover:bg-zinc-800"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          Refresh
        </button>
      </div>

      {error && (
        <div className="rounded-lg border border-rose-500/30 bg-rose-500/10 px-4 py-2.5 text-xs text-rose-300">
          {error}
        </div>
      )}

      {/* Top KPI Cards */}
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <div className="rounded-xl border border-zinc-800 bg-zinc-900 p-4">
          <div className="flex items-center justify-between text-xs text-zinc-400">
            <span>Monthly Spend</span>
            {data.spend.over_ceiling && <StatusBadge status="budget_exceeded" />}
          </div>
          <div className="mt-2 font-mono text-xl font-semibold text-zinc-100 tabular-nums">
            {fmtUsd(data.spend.spend_usd)}{" "}
            <span className="text-xs font-normal text-zinc-400">
              / {fmtUsd(data.spend.ceiling_usd)}
            </span>
          </div>
          <div className="mt-3 h-2 w-full overflow-hidden rounded-full bg-zinc-800">
            <div className={`h-full ${spendColor}`} style={{ width: `${spendPct}%` }} />
          </div>
        </div>

        <div className="rounded-xl border border-zinc-800 bg-zinc-900 p-4">
          <div className="text-xs text-zinc-400">Cost per PR & Task</div>
          <div className="mt-2 font-mono text-xl font-semibold text-zinc-100 tabular-nums">
            {fmtUsd(data.tasks.avg_cost_per_task_usd, 3)}{" "}
            <span className="text-xs font-normal text-zinc-400">/ task</span>
          </div>
          <div className="mt-1 font-mono text-xs text-zinc-400">
            {fmtUsd(data.reviews.avg_cost_per_review_usd, 3)} / review ·{" "}
            {fmtNum(data.reviews.total_reviews)} reviews · {fmtNum(data.tasks.total_tasks)} tasks
          </div>
        </div>

        <div className="rounded-xl border border-zinc-800 bg-zinc-900 p-4">
          <div className="text-xs text-zinc-400">Prompt-Cache Hit Rate</div>
          <div className="mt-2 font-mono text-xl font-semibold text-emerald-300 tabular-nums">
            {fmtPct(data.spend.cache_hit_rate)}
          </div>
          <div className="mt-1 font-mono text-xs text-zinc-400">
            Task runs: {fmtPct(data.tasks.runs.cache_hit_rate)} · {fmtNum(data.tasks.runs.calls)}{" "}
            LLM calls
          </div>
        </div>

        <div className="rounded-xl border border-zinc-800 bg-zinc-900 p-4">
          <div className="text-xs text-zinc-400">Queue & Sandboxes</div>
          <div className="mt-2 font-mono text-xl font-semibold text-zinc-100 tabular-nums">
            {data.tasks.runs.active_sandboxes}{" "}
            <span className="text-xs font-normal text-zinc-400">active sandboxes</span>
          </div>
          <div className="mt-1 font-mono text-xs text-zinc-400">
            Pending: {data.queue.pending} · Running: {data.queue.running} · Dead:{" "}
            <span className={data.queue.dead > 0 ? "text-rose-400" : "text-zinc-400"}>
              {data.queue.dead}
            </span>
          </div>
        </div>
      </div>

      {/* Token Breakdown */}
      <div className="rounded-xl border border-zinc-800 bg-zinc-900 p-5">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold text-zinc-100">
              Task Run Token Breakdown (All Runs)
            </h2>
            <p className="text-xs text-zinc-400">
              Uncached vs cached input, visible vs thinking output, and monthly embedding usage
            </p>
          </div>
          <div className="font-mono text-xs text-zinc-400">
            Monthly embeddings: {fmtNum(data.spend.embedding_tokens)}
          </div>
        </div>
        <TokenBreakdownBar
          uncachedInput={data.tasks.runs.uncached_input_tokens}
          cachedInput={data.tasks.runs.cached_input_tokens}
          visibleOutput={data.tasks.runs.visible_output_tokens}
          thinking={data.tasks.runs.thinking_tokens}
          embedding={data.spend.embedding_tokens}
          calls={data.tasks.runs.calls}
          cacheHitRate={data.tasks.runs.cache_hit_rate}
        />
      </div>

      {/* Code Index Status */}
      <div className="rounded-xl border border-zinc-800 bg-zinc-900">
        <div className="border-b border-zinc-800 px-5 py-3.5">
          <h2 className="text-sm font-semibold text-zinc-100">Repositories & Code Index</h2>
          <p className="text-xs text-zinc-400">
            Code memory embeddings used for PR reviews and task Related Files context
          </p>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="bg-zinc-950/60 text-zinc-400">
              <tr>
                <th className="px-5 py-2.5 font-medium">Repository</th>
                <th className="px-4 py-2.5 font-medium">Branch</th>
                <th className="px-4 py-2.5 font-medium">Tasks</th>
                <th className="px-4 py-2.5 font-medium">Index Status</th>
                <th className="px-4 py-2.5 font-medium">Indexed Files</th>
                <th className="px-4 py-2.5 font-medium">Embedding Model</th>
                <th className="px-5 py-2.5 text-right font-medium">Action</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800">
              {data.repositories.length === 0 ? (
                <tr>
                  <td colSpan={7} className="px-5 py-6 text-center text-zinc-500">
                    No repositories registered for this installation yet.
                  </td>
                </tr>
              ) : (
                data.repositories.map((repo) => (
                  <tr key={repo.id} className="hover:bg-zinc-800/30">
                    <td className="px-5 py-3 font-mono font-medium text-zinc-200">
                      {repo.full_name}
                    </td>
                    <td className="px-4 py-3 font-mono text-zinc-400">{repo.default_branch}</td>
                    <td className="px-4 py-3">
                      <StatusBadge status={repo.task_enabled ? "active" : "deprecated"} />
                    </td>
                    <td className="px-4 py-3">
                      <StatusBadge status={repo.embedding_status} />
                    </td>
                    <td className="px-4 py-3 font-mono text-zinc-300 tabular-nums">
                      {fmtNum(repo.indexed_files)}
                    </td>
                    <td className="px-4 py-3 font-mono text-zinc-400">{repo.embedding_model}</td>
                    <td className="px-5 py-3 text-right">
                      <button
                        onClick={() => void onReindex(repo.id)}
                        disabled={!repo.is_active || busyKey === `repo:${repo.id}`}
                        className="inline-flex items-center gap-1 rounded-md border border-zinc-700 bg-zinc-800 px-2.5 py-1 text-xs font-medium text-zinc-200 hover:bg-zinc-700 disabled:opacity-50"
                      >
                        <RefreshCw
                          className={`h-3 w-3 ${busyKey === `repo:${repo.id}` ? "animate-spin" : ""}`}
                        />
                        Re-index
                      </button>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Dead Jobs */}
      <div className="rounded-xl border border-zinc-800 bg-zinc-900">
        <div className="flex items-center justify-between border-b border-zinc-800 px-5 py-3.5">
          <div>
            <h2 className="text-sm font-semibold text-zinc-100">Dead Jobs</h2>
            <p className="text-xs text-zinc-400">
              Jobs that exhausted retries; retry individually after fixing the root cause
            </p>
          </div>
          <span className="font-mono text-xs text-zinc-400">
            {data.dead_jobs.length} shown
          </span>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="bg-zinc-950/60 text-zinc-400">
              <tr>
                <th className="px-5 py-2.5 font-medium">ID</th>
                <th className="px-4 py-2.5 font-medium">Kind</th>
                <th className="px-4 py-2.5 font-medium">Attempts</th>
                <th className="px-4 py-2.5 font-medium">Last Error</th>
                <th className="px-4 py-2.5 font-medium">Finished</th>
                <th className="px-5 py-2.5 text-right font-medium">Action</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800">
              {data.dead_jobs.length === 0 ? (
                <tr>
                  <td colSpan={6} className="px-5 py-6 text-center text-zinc-500">
                    No dead jobs. Queue is healthy.
                  </td>
                </tr>
              ) : (
                data.dead_jobs.map((job) => (
                  <tr key={job.id} className="hover:bg-zinc-800/30">
                    <td className="px-5 py-3 font-mono text-zinc-300">#{job.id}</td>
                    <td className="px-4 py-3 font-mono text-zinc-200">{job.kind}</td>
                    <td className="px-4 py-3 font-mono text-zinc-400">
                      {job.attempts}/{job.max_attempts}
                    </td>
                    <td className="max-w-md truncate px-4 py-3 font-mono text-rose-300">
                      {job.last_error || "—"}
                    </td>
                    <td className="px-4 py-3 text-zinc-400">{fmtRelative(job.finished_at)}</td>
                    <td className="px-5 py-3 text-right">
                      <button
                        onClick={() => void onRetryJob(job.id)}
                        disabled={busyKey === `job:${job.id}`}
                        className="inline-flex items-center gap-1 rounded-md border border-zinc-700 bg-zinc-800 px-2.5 py-1 text-xs font-medium text-zinc-200 hover:bg-zinc-700 disabled:opacity-50"
                      >
                        <RotateCcw className="h-3 w-3" />
                        Retry
                      </button>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
