import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Activity, Download, ExternalLink, Radio, RefreshCw, RotateCcw, Square } from "lucide-react";
import { Link, useSearchParams } from "react-router-dom";
import { toast } from "sonner";
import { api, fmtUsd, TaskRow } from "../api/client";
import { useAuth } from "../context/AuthContext";
import { exportCsv } from "../lib/export";
import {
  Button,
  Card,
  Column,
  DataTable,
  EmptyState,
  getErrorMessage,
  PageHeader,
  Pagination,
  SearchInput,
  Select,
  StatusBadge,
  statusLabel,
  StopRowClick,
  Tabs,
  TabsList,
  TabsTrigger,
  Timestamp,
  useConfirm,
} from "../ui";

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

type ViewTab = "all" | "active" | "attention" | "merged";

export function TasksPage() {
  const { selectedId, can } = useAuth();
  const confirm = useConfirm();
  const qc = useQueryClient();
  const [searchParams, setSearchParams] = useSearchParams();

  const viewTab = (searchParams.get("view") as ViewTab) || "all";
  const statusFilter = searchParams.get("status") || "";
  const urlQ = searchParams.get("q") || "";
  const offset = Math.max(0, Number(searchParams.get("offset") || 0) || 0);

  const [searchInput, setSearchInput] = useState(urlQ);
  const [flashedIds, setFlashedIds] = useState<Set<number>>(new Set());
  const prevSigRef = useRef<Map<number, string>>(new Map());

  useEffect(() => {
    const t = setTimeout(() => {
      if (searchInput === urlQ) return;
      const next = new URLSearchParams(searchParams);
      if (searchInput.trim()) next.set("q", searchInput.trim());
      else next.delete("q");
      next.delete("offset");
      setSearchParams(next, { replace: true });
    }, 250);
    return () => clearTimeout(t);
  }, [searchInput, urlQ, searchParams, setSearchParams]);

  const effectiveStatus =
    statusFilter ||
    (viewTab === "active"
      ? "running"
      : viewTab === "attention"
        ? "failed"
        : viewTab === "merged"
          ? "pr_merged"
          : "");

  const tasksQuery = useQuery({
    queryKey: ["tasks", selectedId, effectiveStatus, urlQ, offset],
    queryFn: () =>
      api.listTasks(selectedId!, {
        status: effectiveStatus || undefined,
        q: urlQ || undefined,
        offset,
        limit: PAGE_SIZE,
      }),
    enabled: !!selectedId,
    refetchInterval: (q) => {
      const list = q.state.data?.tasks ?? [];
      return list.some((t) => LIVE.has(t.status)) ? 6000 : false;
    },
  });

  const tasks = tasksQuery.data?.tasks ?? [];
  const total = tasksQuery.data?.total ?? 0;
  const hasLive = tasks.some((t) => LIVE.has(t.status));

  // Highlight rows whose status or phase updated on background poll
  useEffect(() => {
    if (!tasks.length) return;
    const changed = new Set<number>();
    const nextMap = new Map<number, string>();
    for (const t of tasks) {
      const sig = `${t.status}:${t.latest_phase ?? ""}:${t.iterations}`;
      nextMap.set(t.id, sig);
      const prev = prevSigRef.current.get(t.id);
      if (prev && prev !== sig) changed.add(t.id);
    }
    prevSigRef.current = nextMap;
    if (changed.size) {
      setFlashedIds(changed);
      const timer = setTimeout(() => setFlashedIds(new Set()), 1500);
      return () => clearTimeout(timer);
    }
  }, [tasks]);

  const cancelMut = useMutation({
    mutationFn: (id: number) => api.cancelTask(selectedId!, id),
    onSuccess: (_res, id) => {
      toast.success(`Stopped task #${id}`);
      void qc.invalidateQueries({ queryKey: ["tasks", selectedId] });
      void qc.invalidateQueries({ queryKey: ["overview", selectedId] });
    },
    onError: (err) => toast.error(getErrorMessage(err, "Failed to stop task")),
  });

  const retryMut = useMutation({
    mutationFn: (id: number) => api.retryTask(selectedId!, id),
    onSuccess: (_res, id) => {
      toast.success(`Re-queued task #${id}`);
      void qc.invalidateQueries({ queryKey: ["tasks", selectedId] });
    },
    onError: (err) => toast.error(getErrorMessage(err, "Failed to retry task")),
  });

  const isAdmin = can("admin");
  const adminReason = isAdmin ? null : "Requires admin role for this installation";

  const setFilterParams = (updates: Record<string, string | null>) => {
    const next = new URLSearchParams(searchParams);
    for (const [k, v] of Object.entries(updates)) {
      if (!v) next.delete(k);
      else next.set(k, v);
    }
    setSearchParams(next, { replace: true });
  };

  const handleStop = async (t: TaskRow) => {
    const ok = await confirm({
      title: `Stop task #${t.id}?`,
      description: `This will terminate the active sandbox for "${t.title}".`,
      consequences: [
        "Any running sandbox container will be killed immediately.",
        "Committed work already pushed to the branch is kept.",
      ],
      confirmLabel: "Stop task",
      tone: "danger",
    });
    if (ok) cancelMut.mutate(t.id);
  };

  const onExport = () => {
    exportCsv("tasks", tasks, [
      { header: "id", value: (t) => t.id },
      { header: "repo", value: (t) => t.repo },
      { header: "source_key", value: (t) => t.source_key },
      { header: "title", value: (t) => t.title },
      { header: "status", value: (t) => t.status },
      { header: "phase", value: (t) => t.latest_phase },
      { header: "runner", value: (t) => t.latest_runner },
      { header: "model", value: (t) => t.latest_model },
      { header: "spend_usd", value: (t) => t.spend_usd },
      { header: "pr_number", value: (t) => t.pr_number },
      { header: "updated_at", value: (t) => t.updated_at },
    ]);
    toast.success("Exported tasks CSV");
  };

  if (!selectedId) {
    return (
      <EmptyState
        icon={Activity}
        title="No installation selected"
        description="Select an installation in the sidebar to inspect live and historical agent tasks."
      />
    );
  }

  const columns: Column<TaskRow>[] = [
    {
      id: "task",
      header: "Task",
      sortValue: (t) => t.id,
      cell: (t) => (
        <div className="min-w-0">
          <Link
            to={`/tasks/${t.id}`}
            className="font-medium text-fg hover:text-accent-fg"
            onClick={(e) => e.stopPropagation()}
          >
            #{t.id} · {t.title}
          </Link>
          <div className="mt-0.5 flex flex-wrap items-center gap-1.5 font-mono text-xs text-fg-subtle">
            <span>{t.repo}</span>
            <span>·</span>
            <span>{t.source_key}</span>
          </div>
        </div>
      ),
    },
    {
      id: "status",
      header: "Status",
      sortValue: (t) => t.status,
      cell: (t) => <StatusBadge status={t.status} />,
    },
    {
      id: "phase",
      header: "Phase / Runner",
      hideBelow: "md",
      cell: (t) => (
        <div>
          <div>{t.latest_phase ? <StatusBadge status={t.latest_phase} /> : <span className="text-fg-subtle">—</span>}</div>
          {t.latest_runner && (
            <div className="mt-1 font-mono text-xs text-fg-subtle">
              {t.latest_runner} · {t.latest_model}
            </div>
          )}
        </div>
      ),
    },
    {
      id: "heartbeat",
      header: "Heartbeat",
      hideBelow: "lg",
      sortValue: (t) => t.latest_heartbeat_at || t.updated_at,
      cell: (t) => <Timestamp iso={t.latest_heartbeat_at || t.updated_at} className="text-fg-muted" />,
    },
    {
      id: "spend",
      header: "Spend",
      align: "right",
      sortValue: (t) => Number(t.spend_usd),
      cell: (t) => <span className="font-mono text-fg tabular">{fmtUsd(t.spend_usd)}</span>,
    },
    {
      id: "pr",
      header: "PR",
      hideBelow: "sm",
      cell: (t) =>
        t.pr_number ? (
          <StopRowClick>
            <a
              href={`https://github.com/${t.repo}/pull/${t.pr_number}`}
              target="_blank"
              rel="noreferrer noopener"
              className="inline-flex items-center gap-1 font-mono text-xs text-success-fg hover:underline"
            >
              #{t.pr_number}
              <ExternalLink className="h-3 w-3" aria-hidden />
            </a>
          </StopRowClick>
        ) : (
          <span className="text-fg-subtle">—</span>
        ),
    },
    {
      id: "controls",
      header: "Controls",
      align: "right",
      cell: (t) => (
        <StopRowClick className="inline-flex items-center gap-1.5">
          {LIVE.has(t.status) && (
            <Button
              size="xs"
              variant="danger-soft"
              icon={Square}
              loading={cancelMut.isPending && cancelMut.variables === t.id}
              disabledReason={adminReason}
              onClick={() => void handleStop(t)}
            >
              Stop
            </Button>
          )}
          {RETRYABLE.has(t.status) && (
            <Button
              size="xs"
              icon={RotateCcw}
              loading={retryMut.isPending && retryMut.variables === t.id}
              disabledReason={adminReason}
              onClick={() => retryMut.mutate(t.id)}
            >
              Retry
            </Button>
          )}
          <Link
            to={`/tasks/${t.id}`}
            className="inline-flex h-7 items-center rounded-md border border-border-strong bg-surface px-2 text-xs font-medium text-fg-muted hover:bg-surface-2 hover:text-fg"
          >
            Inspect
          </Link>
        </StopRowClick>
      ),
    },
  ];

  return (
    <div className="space-y-5">
      <PageHeader
        title="Live Runs & Tasks"
        description={`Click any task to watch live sandbox heartbeats, logs, and token telemetry (${total} matching)`}
        meta={
          hasLive ? (
            <span className="inline-flex items-center gap-1.5 rounded-full border border-info/30 bg-info/10 px-2.5 py-0.5 text-xs font-medium text-info-fg">
              <Radio className="h-3 w-3 animate-pulse" aria-hidden />
              Live polling
            </span>
          ) : null
        }
        actions={
          <>
            <SearchInput
              value={searchInput}
              onChange={setSearchInput}
              placeholder="Search repo, title, key, branch…"
            />
            <Select
              controlSize="sm"
              aria-label="Filter by task status"
              value={statusFilter}
              onChange={(e) =>
                setFilterParams({ status: e.target.value || null, view: null, offset: null })
              }
              className="w-44"
            >
              {STATUSES.map((s) => (
                <option key={s || "all"} value={s}>
                  {s ? statusLabel(s) : "All statuses"}
                </option>
              ))}
            </Select>
            <Button
              size="sm"
              icon={RefreshCw}
              loading={tasksQuery.isFetching}
              onClick={() => void tasksQuery.refetch()}
            >
              Refresh
            </Button>
            <Button size="sm" icon={Download} onClick={onExport} disabled={!tasks.length}>
              CSV
            </Button>
          </>
        }
      />

      <Tabs
        value={statusFilter ? "custom" : viewTab}
        onValueChange={(v) => {
          if (v === "custom") return;
          setFilterParams({ view: v === "all" ? null : v, status: null, offset: null });
        }}
      >
        <TabsList aria-label="Task views">
          <TabsTrigger value="all">All tasks</TabsTrigger>
          <TabsTrigger value="active">Running</TabsTrigger>
          <TabsTrigger value="attention">Failed</TabsTrigger>
          <TabsTrigger value="merged">Merged</TabsTrigger>
          {statusFilter && <TabsTrigger value="custom">{statusLabel(statusFilter)}</TabsTrigger>}
        </TabsList>
      </Tabs>

      <Card>
        <DataTable
          caption="Agent tasks and live sandbox runs"
          rows={tasksQuery.data ? tasks : undefined}
          loading={tasksQuery.isLoading}
          error={tasksQuery.error}
          onRetry={() => void tasksQuery.refetch()}
          columns={columns}
          rowKey={(t) => t.id}
          rowHref={(t) => `/tasks/${t.id}`}
          rowClassName={(t) => (flashedIds.has(t.id) ? "animate-row-flash" : undefined)}
          empty={
            <EmptyState
              compact
              icon={Activity}
              title="No tasks match"
              description="Assign an issue or mention the app on a repository with tasks enabled, or broaden your filters."
            />
          }
        />
        <Pagination
          total={total}
          offset={offset}
          limit={PAGE_SIZE}
          count={tasks.length}
          noun="tasks"
          onPageChange={(nextOffset) =>
            setFilterParams({ offset: nextOffset > 0 ? String(nextOffset) : null })
          }
        />
      </Card>
    </div>
  );
}
