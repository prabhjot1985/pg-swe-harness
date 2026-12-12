import { useCallback, useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { ArrowLeft, ExternalLink, Radio, RotateCcw, Square } from "lucide-react";
import {
  api,
  fmtRelative,
  fmtUsd,
  TaskDetail,
  TaskRun,
  TaskRunEvent,
} from "../api/client";
import { StatusBadge } from "../components/StatusBadge";
import { TokenBreakdownBar } from "../components/TokenBreakdownBar";
import { useAuth } from "../context/AuthContext";

const LIVE = new Set(["queued", "running", "awaiting_review", "iterating"]);
const RETRYABLE = new Set(["failed", "cancelled", "pr_closed", "budget_exhausted"]);

export function TaskDetailPage() {
  const { taskId } = useParams();
  const numericTaskId = Number(taskId);
  const { selectedId } = useAuth();
  const [detail, setDetail] = useState<TaskDetail | null>(null);
  const [selectedRunId, setSelectedRunId] = useState<number | null>(null);
  const [streamState, setStreamState] = useState<"connecting" | "live" | "closed">("connecting");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    if (!selectedId || !numericTaskId) return;
    try {
      const d = await api.getTask(selectedId, numericTaskId);
      setDetail(d);
      setSelectedRunId((prev) => prev ?? d.runs[d.runs.length - 1]?.id ?? null);
    } catch (err: any) {
      setError(err?.message || "Failed to load task");
    }
  }, [selectedId, numericTaskId]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (!selectedId || !numericTaskId) return;
    setStreamState("connecting");
    const url = `/api/portal/installations/${selectedId}/tasks/${numericTaskId}/stream`;
    const es = new EventSource(url, { withCredentials: true });

    es.onopen = () => setStreamState("live");
    es.onerror = () => setStreamState("connecting");

    es.addEventListener("snapshot", (ev) => {
      try {
        const snap = JSON.parse((ev as MessageEvent).data) as {
          task: TaskDetail["task"];
          runs: TaskRun[];
        };
        setDetail((prev) => ({
          task: snap.task,
          runs: snap.runs,
          events: prev?.events ?? [],
        }));
        setSelectedRunId((prev) => prev ?? snap.runs[snap.runs.length - 1]?.id ?? null);
        setStreamState("live");
      } catch {
        // ignore parse errors
      }
    });

    es.addEventListener("run_event", (ev) => {
      try {
        const item = JSON.parse((ev as MessageEvent).data) as TaskRunEvent;
        setDetail((prev) => {
          if (!prev) return prev;
          if (prev.events.some((e) => e.id === item.id)) return prev;
          return { ...prev, events: [...prev.events, item].slice(-200) };
        });
      } catch {
        // ignore parse errors
      }
    });

    return () => {
      es.close();
      setStreamState("closed");
    };
  }, [selectedId, numericTaskId]);

  async function onStop() {
    if (!selectedId || !detail) return;
    setBusy(true);
    try {
      await api.cancelTask(selectedId, detail.task.id);
      await load();
    } catch (err: any) {
      setError(err?.message || "Failed to stop task");
    } finally {
      setBusy(false);
    }
  }

  async function onRetry() {
    if (!selectedId || !detail) return;
    setBusy(true);
    try {
      await api.retryTask(selectedId, detail.task.id);
      await load();
    } catch (err: any) {
      setError(err?.message || "Failed to retry task");
    } finally {
      setBusy(false);
    }
  }

  if (!detail) {
    return (
      <div className="space-y-3">
        <Link to="/tasks" className="inline-flex items-center gap-1.5 text-xs text-zinc-400 hover:text-zinc-200">
          <ArrowLeft className="h-3.5 w-3.5" />
          Back to tasks
        </Link>
        <div className="text-sm text-zinc-400">{error || "Loading live run stream..."}</div>
      </div>
    );
  }

  const { task, runs, events } = detail;
  const activeRun = runs.find((r) => r.id === selectedRunId) ?? runs[runs.length - 1] ?? null;
  const runEvents = activeRun ? events.filter((e) => e.run_id === activeRun.id) : events;
  const runCost = Number(activeRun?.cost_usd ?? 0);
  const runBudget = Math.max(0.01, Number(activeRun?.budget_usd ?? 1));
  const budgetPct = Math.min(100, (runCost / runBudget) * 100);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <Link
            to="/tasks"
            className="inline-flex items-center gap-1.5 text-xs text-zinc-400 hover:text-zinc-200"
          >
            <ArrowLeft className="h-3.5 w-3.5" />
            All tasks
          </Link>
          <div className="mt-2 flex flex-wrap items-center gap-2.5">
            <h1 className="text-xl font-semibold text-zinc-100">
              #{task.id} · {task.title}
            </h1>
            <StatusBadge status={task.status} />
            <span
              className={`inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-[11px] font-medium ${
                streamState === "live"
                  ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                  : "border-zinc-700 bg-zinc-900 text-zinc-400"
              }`}
            >
              <Radio className={`h-3 w-3 ${streamState === "live" ? "animate-pulse" : ""}`} />
              {streamState === "live" ? "Live SSE" : "Connecting"}
            </span>
          </div>
          <div className="mt-1 flex flex-wrap items-center gap-3 font-mono text-xs text-zinc-400">
            <span>{task.repo}</span>
            <span>·</span>
            <span>{task.branch || "no branch"}</span>
            <span>·</span>
            <span>Total spend: {fmtUsd(task.spend_usd)}</span>
            {task.source_url && (
              <a
                href={task.source_url}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 text-sky-400 hover:underline"
              >
                Source <ExternalLink className="h-3 w-3" />
              </a>
            )}
            {task.pr_number && (
              <a
                href={`https://github.com/${task.repo}/pull/${task.pr_number}`}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 text-emerald-400 hover:underline"
              >
                PR #{task.pr_number} <ExternalLink className="h-3 w-3" />
              </a>
            )}
          </div>
        </div>

        <div className="flex items-center gap-2">
          {LIVE.has(task.status) && (
            <button
              onClick={() => void onStop()}
              disabled={busy}
              className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/40 bg-rose-500/15 px-3.5 py-2 text-xs font-semibold text-rose-200 hover:bg-rose-500/25 disabled:opacity-50"
            >
              <Square className="h-3.5 w-3.5" />
              Stop Task
            </button>
          )}
          {RETRYABLE.has(task.status) && (
            <button
              onClick={() => void onRetry()}
              disabled={busy}
              className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/40 bg-emerald-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-emerald-500 disabled:opacity-50"
            >
              <RotateCcw className="h-3.5 w-3.5" />
              Retry Task
            </button>
          )}
        </div>
      </div>

      {error && (
        <div className="rounded-lg border border-rose-500/30 bg-rose-500/10 px-4 py-2 text-xs text-rose-300">
          {error}
        </div>
      )}

      {task.last_error && (
        <div className="rounded-xl border border-rose-500/30 bg-rose-500/10 px-4 py-3 font-mono text-xs text-rose-200">
          Last error: {task.last_error}
        </div>
      )}

      {/* Run Tabs */}
      {runs.length > 0 && (
        <div className="flex flex-wrap gap-2">
          {runs.map((r) => (
            <button
              key={r.id}
              onClick={() => setSelectedRunId(r.id)}
              className={`flex items-center gap-2 rounded-lg border px-3 py-1.5 text-xs font-medium transition ${
                activeRun?.id === r.id
                  ? "border-emerald-500/40 bg-zinc-800 text-zinc-100"
                  : "border-zinc-800 bg-zinc-900 text-zinc-400 hover:bg-zinc-800/60"
              }`}
            >
              <span className="font-mono">
                Run #{r.id} (it {r.iteration}.{r.attempt})
              </span>
              <StatusBadge status={r.current_phase || r.status} />
            </button>
          ))}
        </div>
      )}

      {activeRun ? (
        <div className="space-y-6">
          {/* Active Run Summary & Token Breakdown */}
          <div className="rounded-xl border border-zinc-800 bg-zinc-900 p-5">
            <div className="mb-4 flex flex-wrap items-center justify-between gap-4">
              <div className="space-y-1">
                <div className="flex items-center gap-2">
                  <span className="font-mono text-sm font-semibold text-zinc-100">
                    {activeRun.runner} · {activeRun.model}
                  </span>
                  <StatusBadge status={activeRun.status} />
                  {activeRun.current_phase && <StatusBadge status={activeRun.current_phase} />}
                </div>
                <div className="font-mono text-xs text-zinc-400">
                  Trigger: {activeRun.trigger} · Provider: {activeRun.sandbox_provider} · Last
                  heartbeat: {fmtRelative(activeRun.last_heartbeat_at)}
                </div>
              </div>
              <div className="min-w-48 text-right">
                <div className="font-mono text-sm font-semibold text-zinc-100 tabular-nums">
                  {fmtUsd(activeRun.cost_usd, 4)}{" "}
                  <span className="text-xs font-normal text-zinc-400">
                    / {fmtUsd(activeRun.budget_usd)} budget
                  </span>
                </div>
                <div className="mt-1.5 h-2 w-full overflow-hidden rounded-full bg-zinc-800">
                  <div
                    className={`h-full ${budgetPct >= 90 ? "bg-rose-500" : "bg-sky-500"}`}
                    style={{ width: `${budgetPct}%` }}
                  />
                </div>
              </div>
            </div>

            <TokenBreakdownBar
              uncachedInput={activeRun.token_breakdown.uncached_input}
              cachedInput={activeRun.token_breakdown.cached_input}
              visibleOutput={activeRun.token_breakdown.visible_output}
              thinking={activeRun.token_breakdown.thinking}
              calls={activeRun.token_breakdown.calls}
              cacheHitRate={activeRun.token_breakdown.cache_hit_rate}
            />
          </div>

          <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
            {/* Activity Timeline */}
            <div className="rounded-xl border border-zinc-800 bg-zinc-900 p-5">
              <h2 className="text-sm font-semibold text-zinc-100">Activity Timeline</h2>
              <div className="mt-4 max-h-96 space-y-3 overflow-y-auto pr-1">
                {runEvents.length === 0 ? (
                  <p className="text-xs text-zinc-500">Waiting for sandbox events...</p>
                ) : (
                  runEvents.map((ev) => (
                    <div
                      key={ev.id}
                      className="rounded-lg border border-zinc-800 bg-zinc-950/60 px-3 py-2.5"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex items-center gap-2">
                          <StatusBadge status={ev.phase || ev.kind} />
                          <span className="font-mono text-[11px] text-zinc-500">{ev.kind}</span>
                        </div>
                        <span className="font-mono text-[11px] text-zinc-500">
                          {new Date(ev.created_at).toLocaleTimeString()}
                        </span>
                      </div>
                      <p className="mt-1.5 text-xs text-zinc-200">{ev.message}</p>
                    </div>
                  ))
                )}
              </div>
            </div>

            {/* Live Logs & Verification */}
            <div className="space-y-4">
              <div className="rounded-xl border border-zinc-800 bg-zinc-900 p-5">
                <h2 className="text-sm font-semibold text-zinc-100">Live Sandbox Log Tail</h2>
                <pre className="mt-3 max-h-64 overflow-auto rounded-lg border border-zinc-800 bg-zinc-950 p-3 font-mono text-[11px] leading-relaxed whitespace-pre-wrap text-zinc-300">
                  {activeRun.last_log_tail ||
                    activeRun.log_excerpt ||
                    "No log output streamed yet."}
                </pre>
              </div>

              {activeRun.verification && (
                <div className="rounded-xl border border-zinc-800 bg-zinc-900 p-5">
                  <h2 className="text-sm font-semibold text-zinc-100">Verification & Guardrails</h2>
                  <div className="mt-3 flex flex-wrap gap-3 text-xs">
                    <div className="flex items-center gap-2">
                      <span className="text-zinc-400">Tests:</span>
                      <StatusBadge status={activeRun.verification.sandbox?.tests} />
                    </div>
                    <div className="flex items-center gap-2">
                      <span className="text-zinc-400">Lint:</span>
                      <StatusBadge status={activeRun.verification.sandbox?.lint} />
                    </div>
                    {activeRun.verification.guardrails?.verdict && (
                      <div className="flex items-center gap-2">
                        <span className="text-zinc-400">Guardrails:</span>
                        <StatusBadge status={activeRun.verification.guardrails.verdict} />
                      </div>
                    )}
                  </div>
                  {activeRun.result?.summary_md && (
                    <pre className="mt-3 max-h-48 overflow-auto rounded-lg border border-zinc-800 bg-zinc-950 p-3 font-mono text-[11px] whitespace-pre-wrap text-zinc-300">
                      {activeRun.result.summary_md}
                    </pre>
                  )}
                </div>
              )}
            </div>
          </div>
        </div>
      ) : (
        <div className="rounded-xl border border-zinc-800 bg-zinc-900 p-6 text-xs text-zinc-400">
          Task is queued and waiting for a worker to launch a sandbox.
        </div>
      )}
    </div>
  );
}
