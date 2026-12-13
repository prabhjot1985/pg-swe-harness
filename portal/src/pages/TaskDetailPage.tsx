import { useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Check,
  CheckCircle2,
  Circle,
  Copy,
  Download,
  ExternalLink,
  Radio,
  RotateCcw,
  Square,
  XCircle,
} from "lucide-react";
import { useParams } from "react-router-dom";
import { toast } from "sonner";
import {
  api,
  durationBetween,
  fmtDuration,
  fmtUsd,
  TaskDetail,
  TaskRun,
  TaskRunEvent,
} from "../api/client";
import { TokenBreakdownBar } from "../components/TokenBreakdownBar";
import { useAuth } from "../context/AuthContext";
import {
  Badge,
  Banner,
  Button,
  Card,
  CardBody,
  CardHeader,
  DescriptionList,
  getErrorMessage,
  PageHeader,
  PageSkeleton,
  QueryError,
  SearchInput,
  StatusBadge,
  Switch,
  Timestamp,
  useConfirm,
} from "../ui";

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

// eslint-disable-next-line no-control-regex
const ANSI_RE = /\x1b\[[0-9;]*[A-Za-z]/g;
function stripAnsi(text: string): string {
  return text.replace(ANSI_RE, "");
}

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

function eventMetaPills(meta: Record<string, unknown> | undefined): string[] {
  if (!meta) return [];
  const pills: string[] = [];
  if (meta.pr_number != null) pills.push(`PR #${String(meta.pr_number)}`);
  if (meta.commits != null) pills.push(`commits=${String(meta.commits)}`);
  if (meta.tests) pills.push(`tests=${String(meta.tests)}`);
  if (meta.lint && meta.lint !== "not_configured") pills.push(`lint=${String(meta.lint)}`);
  if (meta.verdict) pills.push(`verdict=${String(meta.verdict)}`);
  if (meta.flags != null && Number(meta.flags) > 0) pills.push(`${String(meta.flags)} warning(s)`);
  if (meta.tool) pills.push(String(meta.tool));
  return pills;
}

export function TaskDetailPage() {
  const { taskId } = useParams();
  const numericTaskId = Number(taskId);
  const { selectedId, can } = useAuth();
  const confirm = useConfirm();
  const qc = useQueryClient();

  const [detail, setDetail] = useState<TaskDetail | null>(null);
  const [selectedRunId, setSelectedRunId] = useState<number | null>(null);
  const pinnedRunRef = useRef(false);
  const timelineRef = useRef<HTMLDivElement>(null);
  const [autoFollow, setAutoFollow] = useState(true);
  const [logSearch, setLogSearch] = useState("");
  const [copiedLog, setCopiedLog] = useState(false);
  const [streamState, setStreamState] = useState<"connecting" | "live" | "closed">("connecting");

  const taskQuery = useQuery({
    queryKey: ["task", selectedId, numericTaskId],
    queryFn: () => api.getTask(selectedId!, numericTaskId),
    enabled: !!selectedId && !!numericTaskId,
  });

  useEffect(() => {
    pinnedRunRef.current = false;
    setSelectedRunId(null);
    setDetail(null);
  }, [selectedId, numericTaskId]);

  useEffect(() => {
    const d = taskQuery.data;
    if (!d) return;
    setDetail((prev) => ({
      task: d.task,
      runs: d.runs,
      events: mergeEvents(prev?.events ?? [], d.events),
    }));
    const latestId = d.runs[d.runs.length - 1]?.id ?? null;
    setSelectedRunId((prev) => (!pinnedRunRef.current || prev === null ? latestId : prev));
  }, [taskQuery.data]);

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
        setSelectedRunId((prev) => (!pinnedRunRef.current || prev === null ? latestId : prev));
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
    return activeRun ? detail.events.filter((e) => e.run_id === activeRun.id) : detail.events;
  }, [detail, activeRun]);

  useEffect(() => {
    const el = timelineRef.current;
    if (el && autoFollow) {
      el.scrollTop = el.scrollHeight;
    }
  }, [runEvents.length, activeRun?.id, autoFollow]);

  const cancelMut = useMutation({
    mutationFn: () => api.cancelTask(selectedId!, detail!.task.id),
    onSuccess: () => {
      toast.success("Stop signal sent to sandbox");
      void qc.invalidateQueries({ queryKey: ["task", selectedId, numericTaskId] });
      void qc.invalidateQueries({ queryKey: ["tasks", selectedId] });
    },
    onError: (err) => toast.error(getErrorMessage(err, "Failed to stop task")),
  });

  const retryMut = useMutation({
    mutationFn: () => {
      pinnedRunRef.current = false;
      return api.retryTask(selectedId!, detail!.task.id);
    },
    onSuccess: () => {
      toast.success("Task re-queued");
      void qc.invalidateQueries({ queryKey: ["task", selectedId, numericTaskId] });
      void qc.invalidateQueries({ queryKey: ["tasks", selectedId] });
    },
    onError: (err) => toast.error(getErrorMessage(err, "Failed to retry task")),
  });

  const isAdmin = can("admin");
  const adminReason = isAdmin ? null : "Requires admin role for this installation";

  if (taskQuery.isLoading && !detail) {
    return <PageSkeleton />;
  }

  if (taskQuery.error && !detail) {
    return <QueryError error={taskQuery.error} onRetry={() => void taskQuery.refetch()} />;
  }

  if (!detail) return null;

  const { task, runs } = detail;
  const runCost = Number(activeRun?.cost_usd ?? 0);
  const runBudget = Math.max(0.01, Number(activeRun?.budget_usd ?? 1));
  const budgetPct = Math.min(100, (runCost / runBudget) * 100);
  const stageStates = computeStageStates(activeRun, runEvents, task.status);
  const legacyMode = Boolean(activeRun?.finished_at && runEvents.length === 0);
  const displayedEvents = legacyMode && activeRun ? synthesizeLegacyEvents(activeRun) : runEvents;

  const rawLog = stripAnsi(activeRun?.last_log_tail || activeRun?.log_excerpt || "");
  const filteredLog = useMemo(() => {
    if (!rawLog) return "";
    if (!logSearch.trim()) return rawLog;
    const needle = logSearch.trim().toLowerCase();
    return rawLog
      .split("\n")
      .filter((line) => line.toLowerCase().includes(needle))
      .join("\n");
  }, [rawLog, logSearch]);

  const handleStop = async () => {
    const ok = await confirm({
      title: `Stop task #${task.id}?`,
      description: `This will kill the active sandbox for "${task.title}".`,
      consequences: [
        "The running container will be terminated.",
        "Any commits already pushed to the branch remain intact.",
      ],
      confirmLabel: "Stop task",
      tone: "danger",
    });
    if (ok) cancelMut.mutate();
  };

  const onCopyLog = async () => {
    if (!rawLog) return;
    try {
      await navigator.clipboard.writeText(rawLog);
      setCopiedLog(true);
      toast.success("Copied log output");
      setTimeout(() => setCopiedLog(false), 1800);
    } catch {
      toast.error("Clipboard unavailable");
    }
  };

  const onDownloadLog = () => {
    if (!rawLog) return;
    const blob = new Blob([rawLog], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `task-${task.id}-run-${activeRun?.id ?? "latest"}.log`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  const verSandbox = activeRun?.verification?.sandbox as
    | { tests?: string; lint?: string }
    | undefined;
  const verGuardrails = activeRun?.verification?.guardrails as { verdict?: string } | undefined;
  const summaryMd = activeRun?.result?.summary_md as string | undefined;

  return (
    <div className="space-y-6">
      <div className="sticky top-14 z-20 -mx-4 border-b border-border bg-canvas/95 px-4 py-3 backdrop-blur sm:-mx-6 sm:px-6">
        <PageHeader
          className="mb-0"
          breadcrumbs={[
            { label: "Live Runs", to: "/tasks" },
            { label: `#${task.id}` },
          ]}
          title={`#${task.id} · ${task.title}`}
          meta={
            <>
              <StatusBadge status={task.status} />
              <span
                className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-medium ${
                  streamState === "live"
                    ? "border-success/30 bg-success/10 text-success-fg"
                    : "border-border bg-surface text-fg-subtle"
                }`}
              >
                <Radio
                  className={`h-3 w-3 ${streamState === "live" ? "animate-pulse" : ""}`}
                  aria-hidden
                />
                {streamState === "live" ? "Live SSE" : "Connecting"}
              </span>
            </>
          }
          actions={
            <>
              {LIVE.has(task.status) && (
                <Button
                  variant="danger-soft"
                  icon={Square}
                  loading={cancelMut.isPending}
                  disabledReason={adminReason}
                  onClick={() => void handleStop()}
                >
                  Stop Task
                </Button>
              )}
              {RETRYABLE.has(task.status) && (
                <Button
                  variant="primary"
                  icon={RotateCcw}
                  loading={retryMut.isPending}
                  disabledReason={adminReason}
                  onClick={() => retryMut.mutate()}
                >
                  Retry Task
                </Button>
              )}
            </>
          }
        />
      </div>

      {/* Metadata Grid */}
      <Card>
        <CardBody>
          <DescriptionList
            columns={4}
            items={[
              { label: "Repository", value: task.repo, mono: true },
              { label: "Branch", value: task.branch || "—", mono: true },
              {
                label: "Runner / Model",
                value: activeRun ? `${activeRun.runner} · ${activeRun.model}` : "Queued",
                mono: true,
              },
              { label: "Total spend", value: fmtUsd(task.spend_usd), mono: true },
              { label: "Started", value: <Timestamp iso={activeRun?.started_at ?? task.created_at} /> },
              {
                label: "Duration",
                value: fmtDuration(durationBetween(activeRun?.started_at, activeRun?.finished_at)),
                mono: true,
              },
              {
                label: "Source",
                value: task.source_url ? (
                  <a
                    href={task.source_url}
                    target="_blank"
                    rel="noreferrer noopener"
                    className="inline-flex items-center gap-1 text-info-fg hover:underline"
                  >
                    {task.source_key} <ExternalLink className="h-3 w-3" aria-hidden />
                  </a>
                ) : (
                  task.source_key
                ),
                mono: true,
              },
              {
                label: "Pull Request",
                value: task.pr_number ? (
                  <a
                    href={`https://github.com/${task.repo}/pull/${task.pr_number}`}
                    target="_blank"
                    rel="noreferrer noopener"
                    className="inline-flex items-center gap-1 text-success-fg hover:underline"
                  >
                    PR #{task.pr_number} <ExternalLink className="h-3 w-3" aria-hidden />
                  </a>
                ) : (
                  "—"
                ),
                mono: true,
              },
            ]}
          />
        </CardBody>
      </Card>

      {task.last_error && (
        <Banner tone="danger" title="Last error">
          <span className="font-mono text-xs">{task.last_error}</span>
        </Banner>
      )}

      {/* Visual Pipeline Stepper */}
      <Card>
        <CardHeader
          title="Execution Pipeline"
          actions={activeRun?.current_phase ? <StatusBadge status={activeRun.current_phase} /> : null}
        />
        <CardBody>
          <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4 lg:grid-cols-7">
            {PIPELINE_STAGES.map((stage, idx) => {
              const st = stageStates[idx];
              const cardCls =
                st === "done"
                  ? "border-success/35 bg-success/10 text-success-fg"
                  : st === "active"
                    ? "border-info/40 bg-info/12 text-info-fg"
                    : st === "failed"
                      ? "border-danger/40 bg-danger/12 text-danger-fg"
                      : "border-border bg-surface-2/50 text-fg-subtle";
              return (
                <div
                  key={stage.id}
                  className={`flex items-center justify-between gap-2 rounded-lg border px-3 py-2.5 text-xs font-medium ${cardCls}`}
                >
                  <div className="flex min-w-0 items-center gap-2">
                    {st === "done" ? (
                      <CheckCircle2 className="h-3.5 w-3.5 shrink-0" aria-hidden />
                    ) : st === "active" ? (
                      <span
                        className="h-2.5 w-2.5 shrink-0 animate-pulse rounded-full bg-current"
                        aria-hidden
                      />
                    ) : st === "failed" ? (
                      <XCircle className="h-3.5 w-3.5 shrink-0" aria-hidden />
                    ) : (
                      <Circle className="h-3.5 w-3.5 shrink-0 opacity-60" aria-hidden />
                    )}
                    <span className="truncate">{stage.label}</span>
                  </div>
                  {stage.id === "submit" && task.pr_number && (
                    <a
                      href={`https://github.com/${task.repo}/pull/${task.pr_number}`}
                      target="_blank"
                      rel="noreferrer noopener"
                      className="shrink-0 font-mono text-[11px] hover:underline"
                    >
                      #{task.pr_number}
                    </a>
                  )}
                </div>
              );
            })}
          </div>
        </CardBody>
      </Card>

      {/* Run Tabs */}
      {runs.length > 0 && (
        <div className="flex flex-wrap gap-2" role="tablist" aria-label="Task run attempts">
          {runs.map((r, idx) => {
            const isLatest = idx === runs.length - 1;
            const selected = activeRun?.id === r.id;
            return (
              <button
                key={r.id}
                type="button"
                role="tab"
                aria-selected={selected}
                onClick={() => {
                  pinnedRunRef.current = !isLatest;
                  setSelectedRunId(r.id);
                }}
                className={`flex items-center gap-2 rounded-lg border px-3 py-1.5 text-xs font-medium transition-colors ${
                  selected
                    ? "border-accent bg-accent/10 text-fg"
                    : "border-border bg-surface text-fg-muted hover:bg-surface-2"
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
          <Card>
            <CardHeader
              title={
                <span className="flex flex-wrap items-center gap-2 font-mono text-sm">
                  {activeRun.runner} · {activeRun.model}
                  <StatusBadge status={activeRun.status} />
                  {activeRun.current_phase && <StatusBadge status={activeRun.current_phase} />}
                </span>
              }
              description={
                <span className="font-mono text-xs">
                  Trigger: {activeRun.trigger} · Provider: {activeRun.sandbox_provider} · Last
                  heartbeat: <Timestamp iso={activeRun.last_heartbeat_at} />
                </span>
              }
              actions={
                <div className="min-w-48 text-right">
                  <div className="font-mono text-sm font-semibold text-fg tabular">
                    {fmtUsd(activeRun.cost_usd, 4)}{" "}
                    <span className="text-xs font-normal text-fg-subtle">
                      / {fmtUsd(activeRun.budget_usd)} budget
                    </span>
                  </div>
                  <div className="mt-1.5 h-2 w-full overflow-hidden rounded-full bg-surface-3">
                    <div
                      className={`h-full ${budgetPct >= 90 ? "bg-danger" : "bg-info"}`}
                      style={{ width: `${budgetPct}%` }}
                    />
                  </div>
                </div>
              }
            />
            <CardBody>
              <TokenBreakdownBar
                uncachedInput={activeRun.token_breakdown.uncached_input}
                cachedInput={activeRun.token_breakdown.cached_input}
                visibleOutput={activeRun.token_breakdown.visible_output}
                thinking={activeRun.token_breakdown.thinking}
                calls={activeRun.token_breakdown.calls}
                cacheHitRate={activeRun.token_breakdown.cache_hit_rate}
              />
            </CardBody>
          </Card>

          <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
            {/* Activity Timeline */}
            <Card>
              <CardHeader
                title="Activity Timeline"
                description={
                  legacyMode
                    ? "Detailed step events were not recorded for this earlier run; showing lifecycle milestones."
                    : `${displayedEvents.length} event${displayedEvents.length === 1 ? "" : "s"}`
                }
                actions={
                  <Switch
                    size="sm"
                    label="Auto-follow"
                    checked={autoFollow}
                    onCheckedChange={setAutoFollow}
                  />
                }
              />
              <CardBody>
                <div
                  ref={timelineRef}
                  aria-live="polite"
                  onScroll={() => {
                    const el = timelineRef.current;
                    if (!el) return;
                    const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
                    if (!atBottom && autoFollow) setAutoFollow(false);
                  }}
                  className="max-h-96 overflow-y-auto pr-1"
                >
                  {displayedEvents.length === 0 ? (
                    <p className="text-sm text-fg-subtle">Waiting for sandbox events…</p>
                  ) : (
                    <div className="relative space-y-3 border-l border-border pl-4">
                      {displayedEvents.map((ev) => {
                        const dotColor =
                          ev.kind === "error" || FAILED_RUN.has(ev.phase || "")
                            ? "bg-danger"
                            : ev.phase === "done" || ev.kind === "guardrails"
                              ? "bg-success"
                              : ev.meta?.tool
                                ? "bg-warning"
                                : "bg-info";
                        const pills = eventMetaPills(ev.meta);
                        return (
                          <div
                            key={ev.id}
                            className="relative rounded-lg border border-border bg-surface-2/50 px-3 py-2.5"
                          >
                            <span
                              className={`absolute top-3.5 -left-[21px] h-2.5 w-2.5 rounded-full border-2 border-surface ${dotColor}`}
                              aria-hidden
                            />
                            <div className="flex items-center justify-between gap-2">
                              <div className="flex flex-wrap items-center gap-1.5">
                                <StatusBadge status={ev.phase || ev.kind} />
                                <StatusBadge status={ev.kind} />
                              </div>
                              <Timestamp
                                iso={ev.created_at}
                                className="font-mono text-xs text-fg-subtle"
                              />
                            </div>
                            <p className="mt-1.5 text-[13px] text-fg">{ev.message}</p>
                            {pills.length > 0 && (
                              <div className="mt-1.5 flex flex-wrap gap-1.5">
                                {pills.map((pill) => (
                                  <Badge key={pill} mono>
                                    {pill}
                                  </Badge>
                                ))}
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              </CardBody>
            </Card>

            {/* Live Logs & Verification */}
            <div className="space-y-4">
              <Card>
                <CardHeader
                  title="Sandbox Log Tail"
                  actions={
                    <>
                      <SearchInput
                        value={logSearch}
                        onChange={setLogSearch}
                        placeholder="Filter log lines…"
                        className="w-44"
                      />
                      <Button
                        size="xs"
                        icon={copiedLog ? Check : Copy}
                        disabled={!rawLog}
                        onClick={() => void onCopyLog()}
                      >
                        {copiedLog ? "Copied" : "Copy"}
                      </Button>
                      <Button
                        size="xs"
                        icon={Download}
                        disabled={!rawLog}
                        onClick={onDownloadLog}
                      >
                        .log
                      </Button>
                    </>
                  }
                />
                <CardBody>
                  <pre
                    aria-live="polite"
                    className="max-h-72 overflow-auto rounded-lg border border-border bg-canvas p-3 font-mono text-xs leading-relaxed whitespace-pre-wrap text-fg-muted"
                  >
                    {filteredLog || (rawLog ? "No lines match your filter." : "No log output streamed yet.")}
                  </pre>
                </CardBody>
              </Card>

              {activeRun.verification && (
                <Card>
                  <CardHeader title="Verification & Guardrails" />
                  <CardBody className="space-y-3">
                    <div className="flex flex-wrap gap-4 text-sm">
                      <div className="flex items-center gap-2">
                        <span className="text-fg-muted">Tests:</span>
                        <StatusBadge status={verSandbox?.tests} />
                      </div>
                      <div className="flex items-center gap-2">
                        <span className="text-fg-muted">Lint:</span>
                        <StatusBadge status={verSandbox?.lint} />
                      </div>
                      {verGuardrails?.verdict && (
                        <div className="flex items-center gap-2">
                          <span className="text-fg-muted">Guardrails:</span>
                          <StatusBadge status={verGuardrails.verdict} />
                        </div>
                      )}
                    </div>
                    {summaryMd && (
                      <pre className="max-h-48 overflow-auto rounded-lg border border-border bg-canvas p-3 font-mono text-xs whitespace-pre-wrap text-fg-muted">
                        {summaryMd}
                      </pre>
                    )}
                  </CardBody>
                </Card>
              )}
            </div>
          </div>
        </div>
      ) : (
        <Card className="p-6 text-sm text-fg-muted">
          Task is queued and waiting for a worker to launch a sandbox.
        </Card>
      )}
    </div>
  );
}
