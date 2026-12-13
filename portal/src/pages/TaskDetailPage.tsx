import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import {
  ArrowLeft,
  CheckCircle2,
  Circle,
  ExternalLink,
  Radio,
  RotateCcw,
  Square,
  XCircle,
} from "lucide-react";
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
const FAILED_RUN = new Set(["failed", "rejected", "timed_out", "budget_exceeded", "cancelled"]);

const PIPELINE_STAGES: ReadonlyArray<{ id: string; label: string; phases: string[] }> = [
  { id: "queued", label: "Queued", phases: ["starting"] },
  { id: "sandbox", label: "Sandbox", phases: ["launched", "cloning", "setup"] },
  { id: "plan", label: "Plan", phases: ["planning"] },
  { id: "implement", label: "Implement", phases: ["implementing", "running"] },
  { id: "verify", label: "Verify", phases: ["verifying"] },
  { id: "guardrails", label: "Guardrails", phases: ["reporting", "guardrails"] },
  { id: "submit", label: "Submit PR", phases: ["publishing", "done"] },
];

type StageState = "done" | "active" | "failed" | "pending";

function stageIndexForPhase(phase: string | null | undefined): number {
  if (!phase) return -1;
  return PIPELINE_STAGES.findIndex((s) => s.phases.includes(phase));
}

function computeStageStates(
  activeRun: TaskRun | null,
  runEvents: TaskRunEvent[],
  taskStatus: string
): StageState[] {
  if (!activeRun) {
    return PIPELINE_STAGES.map((_, i) =>
      i === 0 ? (taskStatus === "failed" ? "failed" : "active") : "pending"
    );
  }
  if (activeRun.status === "succeeded" || activeRun.current_phase === "done") {
    return PIPELINE_STAGES.map(() => "done");
  }
  let highestIdx = stageIndexForPhase(activeRun.current_phase);
  for (const ev of runEvents) {
    const idx = stageIndexForPhase(ev.phase);
    if (idx > highestIdx) highestIdx = idx;
  }
  if (highestIdx < 0) highestIdx = 0;

  const isFailed = FAILED_RUN.has(activeRun.status);
  return PIPELINE_STAGES.map((_, i) => {
    if (i < highestIdx) return "done";
    if (i === highestIdx) return isFailed ? "failed" : "active";
    return "pending";
  });
}

function mergeEvents(existing: TaskRunEvent[], incoming: TaskRunEvent[]): TaskRunEvent[] {
  if (incoming.length === 0) return existing;
  const byId = new Map<number, TaskRunEvent>();
  for (const ev of existing) byId.set(ev.id, ev);
  for (const ev of incoming) byId.set(ev.id, ev);
  return Array.from(byId.values())
    .sort((a, b) => a.id - b.id)
    .slice(-200);
}

function synthesizeLegacyEvents(run: TaskRun): TaskRunEvent[] {
  const items: TaskRunEvent[] = [
    {
      id: -1,
      run_id: run.id,
      kind: "status",
      phase: "starting",
      message: `Run #${run.id} queued (${run.runner} · ${run.model})`,
      meta: {},
      created_at: run.created_at,
    },
  ];
  if (run.started_at) {
    items.push({
      id: -2,
      run_id: run.id,
      kind: "status",
      phase: "running",
      message: "Sandbox started",
      meta: {},
      created_at: run.started_at,
    });
  }
  if (run.finished_at) {
    items.push({
      id: -3,
      run_id: run.id,
      kind: FAILED_RUN.has(run.status) ? "error" : "status",
      phase: run.status === "succeeded" ? "done" : run.status,
      message: run.failure_reason
        ? `Run finished (${run.status}: ${run.failure_reason})`
        : `Run finished (${run.status})`,
      meta: {},
      created_at: run.finished_at,
    });
  }
  return items;
}

function eventMetaPills(meta: Record<string, any> | undefined): string[] {
  if (!meta) return [];
  const pills: string[] = [];
  if (meta.pr_number != null) pills.push(`PR #${meta.pr_number}`);
  if (meta.commits != null) pills.push(`commits=${meta.commits}`);
  if (meta.tests) pills.push(`tests=${meta.tests}`);
  if (meta.lint && meta.lint !== "not_configured") pills.push(`lint=${meta.lint}`);
  if (meta.verdict) pills.push(`verdict=${meta.verdict}`);
  if (meta.flags != null && Number(meta.flags) > 0) pills.push(`${meta.flags} warning(s)`);
  if (meta.tool) pills.push(String(meta.tool));
  return pills;
}

export function TaskDetailPage() {
  const { taskId } = useParams();
  const numericTaskId = Number(taskId);
  const { selectedId } = useAuth();
  const [detail, setDetail] = useState<TaskDetail | null>(null);
  const [selectedRunId, setSelectedRunId] = useState<number | null>(null);
  const pinnedRunRef = useRef(false);
  const timelineRef = useRef<HTMLDivElement>(null);
  const stickToBottomRef = useRef(true);
  const [streamState, setStreamState] = useState<"connecting" | "live" | "closed">("connecting");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    if (!selectedId || !numericTaskId) return;
    try {
      const d = await api.getTask(selectedId, numericTaskId);
      setDetail((prev) => ({
        task: d.task,
        runs: d.runs,
        events: mergeEvents(prev?.events ?? [], d.events),
      }));
      const latestId = d.runs[d.runs.length - 1]?.id ?? null;
      setSelectedRunId((prev) => {
        if (!pinnedRunRef.current || prev === null) return latestId;
        return prev;
      });
    } catch (err: any) {
      setError(err?.message || "Failed to load task");
    }
  }, [selectedId, numericTaskId]);

  useEffect(() => {
    pinnedRunRef.current = false;
    setSelectedRunId(null);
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
        const latestId = snap.runs[snap.runs.length - 1]?.id ?? null;
        setSelectedRunId((prev) => {
          if (!pinnedRunRef.current || prev === null) return latestId;
          return prev;
        });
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
          return { ...prev, events: mergeEvents(prev.events, [item]) };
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

  const activeRun = useMemo(() => {
    if (!detail) return null;
    return (
      detail.runs.find((r) => r.id === selectedRunId) ??
      detail.runs[detail.runs.length - 1] ??
      null
    );
  }, [detail, selectedRunId]);

  const runEvents = useMemo(() => {
    if (!detail) return [];
    return activeRun
      ? detail.events.filter((e) => e.run_id === activeRun.id)
      : detail.events;
  }, [detail, activeRun]);

  useEffect(() => {
    const el = timelineRef.current;
    if (el && stickToBottomRef.current) {
      el.scrollTop = el.scrollHeight;
    }
  }, [runEvents.length, activeRun?.id]);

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
      pinnedRunRef.current = false;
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
        <Link
          to="/tasks"
          className="inline-flex items-center gap-1.5 text-xs text-zinc-400 hover:text-zinc-200"
        >
          <ArrowLeft className="h-3.5 w-3.5" />
          Back to tasks
        </Link>
        <div className="text-sm text-zinc-400">{error || "Loading live run stream..."}</div>
      </div>
    );
  }

  const { task, runs } = detail;
  const runCost = Number(activeRun?.cost_usd ?? 0);
  const runBudget = Math.max(0.01, Number(activeRun?.budget_usd ?? 1));
  const budgetPct = Math.min(100, (runCost / runBudget) * 100);
  const stageStates = computeStageStates(activeRun, runEvents, task.status);
  const legacyMode = Boolean(activeRun?.finished_at && runEvents.length === 0);
  const displayedEvents = legacyMode && activeRun ? synthesizeLegacyEvents(activeRun) : runEvents;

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

      {/* Visual Pipeline Stepper */}
      <div className="rounded-xl border border-zinc-800 bg-zinc-900 px-5 py-4">
        <div className="mb-3 flex items-center justify-between">
          <span className="text-xs font-semibold uppercase tracking-wider text-zinc-400">
            Execution Pipeline
          </span>
          {activeRun?.current_phase && <StatusBadge status={activeRun.current_phase} />}
        </div>
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-7">
          {PIPELINE_STAGES.map((stage, idx) => {
            const st = stageStates[idx];
            const cardCls =
              st === "done"
                ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-200"
                : st === "active"
                ? "border-sky-500/40 bg-sky-500/15 text-sky-200"
                : st === "failed"
                ? "border-rose-500/40 bg-rose-500/15 text-rose-200"
                : "border-zinc-800 bg-zinc-950/60 text-zinc-500";
            return (
              <div
                key={stage.id}
                className={`flex items-center justify-between gap-2 rounded-lg border px-3 py-2 text-xs font-medium ${cardCls}`}
              >
                <div className="flex min-w-0 items-center gap-2">
                  {st === "done" ? (
                    <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-400" />
                  ) : st === "active" ? (
                    <span className="h-2.5 w-2.5 shrink-0 animate-pulse rounded-full bg-sky-400" />
                  ) : st === "failed" ? (
                    <XCircle className="h-3.5 w-3.5 shrink-0 text-rose-400" />
                  ) : (
                    <Circle className="h-3.5 w-3.5 shrink-0 text-zinc-600" />
                  )}
                  <span className="truncate">{stage.label}</span>
                </div>
                {stage.id === "submit" && task.pr_number && (
                  <a
                    href={`https://github.com/${task.repo}/pull/${task.pr_number}`}
                    target="_blank"
                    rel="noreferrer"
                    className="shrink-0 font-mono text-[11px] text-emerald-300 hover:underline"
                  >
                    #{task.pr_number}
                  </a>
                )}
              </div>
            );
          })}
        </div>
      </div>

      {/* Run Tabs */}
      {runs.length > 0 && (
        <div className="flex flex-wrap gap-2">
          {runs.map((r, idx) => {
            const isLatest = idx === runs.length - 1;
            return (
              <button
                key={r.id}
                onClick={() => {
                  pinnedRunRef.current = !isLatest;
                  setSelectedRunId(r.id);
                }}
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
            );
          })}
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
              <div className="flex items-center justify-between">
                <h2 className="text-sm font-semibold text-zinc-100">Activity Timeline</h2>
                <span className="font-mono text-[11px] text-zinc-400">
                  {displayedEvents.length} event{displayedEvents.length === 1 ? "" : "s"}
                </span>
              </div>
              {legacyMode && (
                <p className="mt-2 text-[11px] text-zinc-400">
                  Detailed step events were not recorded for this earlier run; showing run
                  lifecycle milestones.
                </p>
              )}
              <div
                ref={timelineRef}
                onScroll={() => {
                  const el = timelineRef.current;
                  if (!el) return;
                  stickToBottomRef.current =
                    el.scrollHeight - el.scrollTop - el.clientHeight < 40;
                }}
                className="mt-4 max-h-96 overflow-y-auto pr-1"
              >
                {displayedEvents.length === 0 ? (
                  <p className="text-xs text-zinc-500">Waiting for sandbox events...</p>
                ) : (
                  <div className="relative space-y-3 border-l border-zinc-800 pl-4">
                    {displayedEvents.map((ev) => {
                      const dotColor =
                        ev.kind === "error" || FAILED_RUN.has(ev.phase || "")
                          ? "bg-rose-400"
                          : ev.phase === "done" || ev.kind === "guardrails"
                          ? "bg-emerald-400"
                          : ev.meta?.tool
                          ? "bg-amber-400"
                          : "bg-sky-400";
                      const pills = eventMetaPills(ev.meta);
                      return (
                        <div
                          key={ev.id}
                          className="relative rounded-lg border border-zinc-800 bg-zinc-950/60 px-3 py-2.5"
                        >
                          <span
                            className={`absolute top-3.5 -left-[21px] h-2.5 w-2.5 rounded-full border-2 border-zinc-900 ${dotColor}`}
                          />
                          <div className="flex items-center justify-between gap-2">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <StatusBadge status={ev.phase || ev.kind} />
                              <StatusBadge status={ev.kind} />
                            </div>
                            <span className="shrink-0 font-mono text-[11px] text-zinc-500">
                              {new Date(ev.created_at).toLocaleTimeString()}
                            </span>
                          </div>
                          <p className="mt-1.5 text-xs text-zinc-200">{ev.message}</p>
                          {pills.length > 0 && (
                            <div className="mt-1.5 flex flex-wrap gap-1.5">
                              {pills.map((pill) => (
                                <span
                                  key={pill}
                                  className="rounded border border-zinc-800 bg-zinc-900 px-1.5 py-0.5 font-mono text-[10px] text-zinc-400"
                                >
                                  {pill}
                                </span>
                              ))}
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>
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
                  <h2 className="text-sm font-semibold text-zinc-100">
                    Verification & Guardrails
                  </h2>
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
