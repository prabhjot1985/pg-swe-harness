import { useCallback, useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { ExternalLink, RefreshCw, RotateCcw, Square } from "lucide-react";
import { api, fmtRelative, fmtUsd, TaskRow } from "../api/client";
import { EmptyState } from "../components/EmptyState";
import { Pagination } from "../components/Pagination";
import { StatusBadge } from "../components/StatusBadge";
import { useAuth } from "../context/AuthContext";

const STATUSES = [
  "",
  "queued",
  "running",
  "awaiting_review",
  "iterating",
  "pr_merged",
  "pr_closed",
  "failed",
  "cancelled",
  "budget_exhausted",
];

const LIVE = new Set(["queued", "running", "awaiting_review", "iterating"]);
const RETRYABLE = new Set(["failed", "cancelled", "pr_closed", "budget_exhausted"]);
const PAGE_SIZE = 50;

export function TasksPage() {
  const { selectedId } = useAuth();
  const [searchParams, setSearchParams] = useSearchParams();
  const [tasks, setTasks] = useState<TaskRow[]>([]);
  const [total, setTotal] = useState(0);
  const [statusFilter, setStatusFilter] = useState(() => searchParams.get("status") || "");
  const [searchInput, setSearchInput] = useState(() => searchParams.get("q") || "");
  const [debouncedQ, setDebouncedQ] = useState(() => searchParams.get("q") || "");
  const [offset, setOffset] = useState(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<number | null>(null);

  useEffect(() => {
    const t = setTimeout(() => {
      setDebouncedQ(searchInput);
      setOffset(0);
    }, 250);
    return () => clearTimeout(t);
  }, [searchInput]);

  useEffect(() => {
    const next = new URLSearchParams();
    if (statusFilter) next.set("status", statusFilter);
    if (debouncedQ) next.set("q", debouncedQ);
    setSearchParams(next, { replace: true });
  }, [statusFilter, debouncedQ, setSearchParams]);

  const load = useCallback(async () => {
    if (!selectedId) return;
    setLoading(true);
    setError(null);
    try {
      const res = await api.listTasks(selectedId, {
        status: statusFilter || undefined,
        q: debouncedQ || undefined,
        offset,
        limit: PAGE_SIZE,
      });
      setTasks(res.tasks);
      setTotal(res.total);
    } catch (err: any) {
      setError(err?.message || "Failed to load tasks");
    } finally {
      setLoading(false);
    }
  }, [selectedId, statusFilter, debouncedQ, offset]);

  useEffect(() => {
    void load();
  }, [load]);

  async function onStop(id: number) {
    if (!selectedId) return;
    setBusyId(id);
    try {
      await api.cancelTask(selectedId, id);
      await load();
    } catch (err: any) {
      setError(err?.message || "Failed to cancel task");
    } finally {
      setBusyId(null);
    }
  }

  async function onRetry(id: number) {
    if (!selectedId) return;
    setBusyId(id);
    try {
      await api.retryTask(selectedId, id);
      await load();
    } catch (err: any) {
      setError(err?.message || "Failed to retry task");
    } finally {
      setBusyId(null);
    }
  }

  if (!selectedId) {
    return (
      <EmptyState
        title="No installation selected"
        description="Select an installation in the sidebar to inspect live and historical agent tasks."
      />
    );
  }

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-semibold text-zinc-100">Live Runs & Tasks</h1>
          <p className="text-xs text-zinc-400">
            Click any task to watch live sandbox heartbeats, logs, and token telemetry ({total}{" "}
            matching)
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <input
            type="text"
            value={searchInput}
            onChange={(e) => setSearchInput(e.target.value)}
            placeholder="Search repo, title, key, branch..."
            className="w-56 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs text-zinc-100 placeholder-zinc-500 focus:border-emerald-500 focus:outline-none"
          />
          <select
            value={statusFilter}
            onChange={(e) => {
              setStatusFilter(e.target.value);
              setOffset(0);
            }}
            className="rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs text-zinc-100 focus:border-emerald-500 focus:outline-none"
          >
            {STATUSES.map((s) => (
              <option key={s || "all"} value={s}>
                {s || "All statuses"}
              </option>
            ))}
          </select>
          <button
            onClick={() => void load()}
            className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs font-medium text-zinc-200 hover:bg-zinc-800"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
            Refresh
          </button>
        </div>
      </div>

      {error && (
        <div className="rounded-lg border border-rose-500/30 bg-rose-500/10 px-4 py-2 text-xs text-rose-300">
          {error}
        </div>
      )}

      <div className="overflow-hidden rounded-xl border border-zinc-800 bg-zinc-900">
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="bg-zinc-950/60 text-zinc-400">
              <tr>
                <th className="px-5 py-2.5 font-medium">Task</th>
                <th className="px-4 py-2.5 font-medium">Status</th>
                <th className="px-4 py-2.5 font-medium">Phase / Runner</th>
                <th className="px-4 py-2.5 font-medium">Heartbeat</th>
                <th className="px-4 py-2.5 font-medium">Spend</th>
                <th className="px-4 py-2.5 font-medium">PR</th>
                <th className="px-5 py-2.5 text-right font-medium">Controls</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800">
              {tasks.length === 0 ? (
                <tr>
                  <td colSpan={7} className="px-5 py-10 text-center text-zinc-500">
                    No tasks match the current filter.
                  </td>
                </tr>
              ) : (
                tasks.map((t) => (
                  <tr key={t.id} className="hover:bg-zinc-800/30">
                    <td className="px-5 py-3">
                      <Link
                        to={`/tasks/${t.id}`}
                        className="font-medium text-zinc-100 hover:text-emerald-300"
                      >
                        #{t.id} · {t.title}
                      </Link>
                      <div className="mt-0.5 flex items-center gap-2 font-mono text-[11px] text-zinc-400">
                        <span>{t.repo}</span>
                        <span>·</span>
                        <span>{t.source_key}</span>
                      </div>
                    </td>
                    <td className="px-4 py-3">
                      <StatusBadge status={t.status} />
                    </td>
                    <td className="px-4 py-3">
                      <div className="flex items-center gap-1.5">
                        {t.latest_phase ? (
                          <StatusBadge status={t.latest_phase} />
                        ) : (
                          <span className="text-zinc-500">—</span>
                        )}
                      </div>
                      {t.latest_runner && (
                        <div className="mt-0.5 font-mono text-[11px] text-zinc-400">
                          {t.latest_runner} · {t.latest_model}
                        </div>
                      )}
                    </td>
                    <td className="px-4 py-3 text-zinc-400">
                      {fmtRelative(t.latest_heartbeat_at || t.updated_at)}
                    </td>
                    <td className="px-4 py-3 font-mono text-zinc-200 tabular-nums">
                      {fmtUsd(t.spend_usd)}
                    </td>
                    <td className="px-4 py-3 font-mono text-zinc-300">
                      {t.pr_number ? (
                        <a
                          href={`https://github.com/${t.repo}/pull/${t.pr_number}`}
                          target="_blank"
                          rel="noreferrer"
                          className="inline-flex items-center gap-1 text-emerald-400 hover:underline"
                        >
                          #{t.pr_number}
                          <ExternalLink className="h-3 w-3" />
                        </a>
                      ) : (
                        "—"
                      )}
                    </td>
                    <td className="px-5 py-3 text-right">
                      <div className="inline-flex items-center gap-1.5">
                        {LIVE.has(t.status) && (
                          <button
                            onClick={() => void onStop(t.id)}
                            disabled={busyId === t.id}
                            className="inline-flex items-center gap-1 rounded-md border border-rose-500/40 bg-rose-500/15 px-2.5 py-1 text-xs font-medium text-rose-300 hover:bg-rose-500/25 disabled:opacity-50"
                          >
                            <Square className="h-3 w-3" />
                            Stop
                          </button>
                        )}
                        {RETRYABLE.has(t.status) && (
                          <button
                            onClick={() => void onRetry(t.id)}
                            disabled={busyId === t.id}
                            className="inline-flex items-center gap-1 rounded-md border border-zinc-700 bg-zinc-800 px-2.5 py-1 text-xs font-medium text-zinc-200 hover:bg-zinc-700 disabled:opacity-50"
                          >
                            <RotateCcw className="h-3 w-3" />
                            Retry
                          </button>
                        )}
                        <Link
                          to={`/tasks/${t.id}`}
                          className="rounded-md border border-zinc-700 bg-zinc-950 px-2.5 py-1 text-xs font-medium text-zinc-300 hover:bg-zinc-800"
                        >
                          Inspect
                        </Link>
                      </div>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>

      <Pagination
        total={total}
        offset={offset}
        limit={PAGE_SIZE}
        count={tasks.length}
        onPageChange={setOffset}
      />
    </div>
  );
}
