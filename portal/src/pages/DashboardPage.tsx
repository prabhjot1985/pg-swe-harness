import { useMemo } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  ArrowDownRight,
  ArrowUpRight,
  Download,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  TrendingUp,
} from "lucide-react";
import { Link, useSearchParams } from "react-router-dom";
import { toast } from "sonner";
import {
  api,
  DailySpendPoint,
  DeadJob,
  fmtCompact,
  fmtDate,
  fmtNum,
  fmtPct,
  fmtUsd,
  OverviewWindow,
  pctChange,
  RepositoryInfo,
  toNumber,
} from "../api/client";
import { TokenBreakdownBar } from "../components/TokenBreakdownBar";
import { useAuth } from "../context/AuthContext";
import { exportCsv } from "../lib/export";
import {
  Badge,
  Banner,
  Button,
  Card,
  CardBody,
  CardHeader,
  Column,
  DataTable,
  EmptyState,
  getErrorMessage,
  PageHeader,
  QueryError,
  SearchInput,
  SegmentedControl,
  Select,
  SkeletonCard,
  SkeletonStatGrid,
  StatusBadge,
  StopRowClick,
  Timestamp,
  Tooltip,
  useConfirm,
} from "../ui";

const WINDOWS: Array<{ value: OverviewWindow; label: string }> = [
  { value: "24h", label: "24h" },
  { value: "7d", label: "7d" },
  { value: "30d", label: "30d" },
  { value: "all", label: "All time" },
];

type RepoFilter = "all" | "ready" | "unindexed" | "tasks";

function SpendSparkline({
  points,
  ceiling,
  monthlySpend,
}: {
  points: DailySpendPoint[];
  ceiling: number;
  monthlySpend: number;
}) {
  if (!points.length) return null;
  const vals = points.map((p) => toNumber(p.spend_usd));
  const maxVal = Math.max(0.01, ...vals);
  const w = 320;
  const h = 64;
  const step = points.length > 1 ? w / (points.length - 1) : w;
  const coords = vals.map((v, i) => {
    const x = i * step;
    const y = h - 6 - (v / maxVal) * (h - 14);
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  });
  const area = `0,${h} ${coords.join(" ")} ${w},${h}`;

  // Simple 7-day rolling burn rate forecast
  const recent7 = vals.slice(-7);
  const avgDaily = recent7.reduce((a, b) => a + b, 0) / Math.max(1, recent7.length);
  const remaining = Math.max(0, ceiling - monthlySpend);
  const daysToCeiling = avgDaily > 0.0001 ? Math.ceil(remaining / avgDaily) : null;
  const now = new Date();
  const endOfMonth = new Date(now.getFullYear(), now.getMonth() + 1, 0);
  const daysLeftInMonth = Math.max(1, endOfMonth.getDate() - now.getDate());
  const projectedHit =
    daysToCeiling != null && daysToCeiling <= daysLeftInMonth
      ? new Date(now.getTime() + daysToCeiling * 86_400_000)
      : null;

  return (
    <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
      <div className="space-y-1">
        <div className="flex items-center gap-1.5 text-xs font-medium text-fg-muted">
          <TrendingUp className="h-3.5 w-3.5 text-accent-fg" aria-hidden />
          30-day daily spend ({fmtUsd(avgDaily)}/day 7d avg)
        </div>
        <p className="text-xs text-fg-subtle">
          {monthlySpend >= ceiling
            ? "Monthly ceiling reached. New runs and reviews are paused."
            : projectedHit
              ? `At current pace, ceiling reached around ${fmtDate(projectedHit)}.`
              : "At current pace, spend stays within the monthly ceiling."}
        </p>
      </div>
      <div className="shrink-0">
        <svg
          viewBox={`0 0 ${w} ${h}`}
          className="h-14 w-full sm:w-64"
          role="img"
          aria-label="30-day daily spend chart"
        >
          <polygon points={area} fill="color-mix(in oklab, var(--accent) 16%, transparent)" />
          <polyline
            fill="none"
            stroke="var(--accent)"
            strokeWidth="2"
            strokeLinejoin="round"
            strokeLinecap="round"
            points={coords.join(" ")}
          />
        </svg>
      </div>
    </div>
  );
}

function DeltaPill({ curr, prev }: { curr: number; prev: number | undefined }) {
  if (prev == null) return null;
  const delta = pctChange(curr, prev);
  if (delta == null) return null;
  const up = delta >= 0;
  const Icon = up ? ArrowUpRight : ArrowDownRight;
  return (
    <span
      className={`inline-flex items-center gap-0.5 text-xs font-medium tabular ${
        up ? "text-warning-fg" : "text-success-fg"
      }`}
    >
      <Icon className="h-3.5 w-3.5" aria-hidden />
      {Math.abs(delta * 100).toFixed(0)}% vs prev
    </span>
  );
}

export function DashboardPage() {
  const { selectedId, can } = useAuth();
  const confirm = useConfirm();
  const qc = useQueryClient();
  const [searchParams, setSearchParams] = useSearchParams();

  const windowVal = (searchParams.get("window") as OverviewWindow) || "30d";
  const repoQuery = searchParams.get("repo_q") || "";
  const repoFilter = (searchParams.get("repo_filter") as RepoFilter) || "all";

  const setParam = (key: string, val: string, defaultVal = "") => {
    const next = new URLSearchParams(searchParams);
    if (!val || val === defaultVal) next.delete(key);
    else next.set(key, val);
    setSearchParams(next, { replace: true });
  };

  const overviewQuery = useQuery({
    queryKey: ["overview", selectedId, windowVal],
    queryFn: () => api.overview(selectedId!, windowVal),
    enabled: !!selectedId,
  });

  const reindexRepo = useMutation({
    mutationFn: (repoId: number) => api.reindexRepo(selectedId!, repoId),
    onSuccess: () => {
      toast.success("Repository re-index queued");
      void qc.invalidateQueries({ queryKey: ["overview", selectedId] });
    },
    onError: (err) => toast.error(getErrorMessage(err, "Failed to queue re-index")),
  });

  const reindexPending = useMutation({
    mutationFn: () => api.reindexPending(selectedId!),
    onSuccess: (res) => {
      toast.success(`Queued re-index for ${res.queued} repositories`);
      void qc.invalidateQueries({ queryKey: ["overview", selectedId] });
    },
    onError: (err) => toast.error(getErrorMessage(err, "Failed to queue pending re-index")),
  });

  const retryJob = useMutation({
    mutationFn: (jobId: number) => api.retryJob(selectedId!, jobId),
    onSuccess: () => {
      toast.success("Job re-queued");
      void qc.invalidateQueries({ queryKey: ["overview", selectedId] });
    },
    onError: (err) => toast.error(getErrorMessage(err, "Failed to retry job")),
  });

  const retryAllDead = useMutation({
    mutationFn: () => api.retryDeadJobs(selectedId!),
    onSuccess: (res) => {
      toast.success(`Re-queued ${res.retried} dead job(s)`);
      void qc.invalidateQueries({ queryKey: ["overview", selectedId] });
    },
    onError: (err) => toast.error(getErrorMessage(err, "Failed to retry dead jobs")),
  });

  const data = overviewQuery.data;
  const isAdmin = can("admin");
  const adminReason = isAdmin ? null : "Requires admin role for this installation";

  const filteredRepos = useMemo(() => {
    const repos = data?.repositories ?? [];
    const q = repoQuery.trim().toLowerCase();
    return repos.filter((r) => {
      if (q && !r.full_name.toLowerCase().includes(q)) return false;
      if (repoFilter === "ready") return r.embedding_status === "ready";
      if (repoFilter === "unindexed") return r.embedding_status !== "ready";
      if (repoFilter === "tasks") return r.task_enabled;
      return true;
    });
  }, [data?.repositories, repoQuery, repoFilter]);

  if (!selectedId) {
    return (
      <EmptyState
        icon={ShieldCheck}
        title="No installation selected"
        description="Install the GitHub App on an organization or repository to see spend, live runs, and index health."
      />
    );
  }

  if (overviewQuery.isLoading && !data) {
    return (
      <div className="space-y-6">
        <PageHeader title="Overview" description="Loading installation telemetry…" />
        <SkeletonStatGrid />
        <SkeletonCard />
      </div>
    );
  }

  if (overviewQuery.error && !data) {
    return <QueryError error={overviewQuery.error} onRetry={() => void overviewQuery.refetch()} />;
  }

  if (!data) return null;

  const spendVal = toNumber(data.spend.spend_usd);
  const ceilVal = Math.max(0.01, toNumber(data.spend.ceiling_usd));
  const spendPct = Math.min(100, (spendVal / ceilVal) * 100);
  const spendBar =
    spendPct >= 95 ? "bg-danger" : spendPct >= 75 ? "bg-warning" : "bg-success";

  const att = data.attention;
  const hasAttention =
    att.active_sandboxes > 0 ||
    att.failed_reviews > 0 ||
    att.failed_tasks > 0 ||
    att.dead_jobs > 0;
  const pendingRepoCount = data.repositories.filter(
    (r) => r.is_active && r.embedding_status !== "ready"
  ).length;

  const repoColumns: Column<RepositoryInfo>[] = [
    {
      id: "name",
      header: "Repository",
      sortValue: (r) => r.full_name,
      cell: (r) => <span className="font-mono font-medium text-fg">{r.full_name}</span>,
    },
    {
      id: "branch",
      header: "Branch",
      hideBelow: "md",
      sortValue: (r) => r.default_branch,
      cell: (r) => <span className="font-mono text-fg-muted">{r.default_branch}</span>,
    },
    {
      id: "tasks",
      header: "Tasks",
      sortValue: (r) => (r.task_enabled ? 1 : 0),
      cell: (r) => <StatusBadge status={r.task_enabled ? "enabled" : "disabled"} />,
    },
    {
      id: "embedding",
      header: "Index Status",
      sortValue: (r) => r.embedding_status,
      cell: (r) => <StatusBadge status={r.embedding_status} />,
    },
    {
      id: "files",
      header: "Indexed Files",
      align: "right",
      sortValue: (r) => r.indexed_files,
      cell: (r) => <span className="font-mono text-fg tabular">{fmtNum(r.indexed_files)}</span>,
    },
    {
      id: "model",
      header: "Embedding Model",
      hideBelow: "lg",
      cell: (r) => <span className="font-mono text-xs text-fg-muted">{r.embedding_model}</span>,
    },
    {
      id: "action",
      header: "Action",
      align: "right",
      cell: (r) => (
        <StopRowClick>
          <Button
            size="xs"
            icon={RefreshCw}
            loading={reindexRepo.isPending && reindexRepo.variables === r.id}
            disabled={!r.is_active}
            disabledReason={!r.is_active ? "Repository is inactive" : adminReason}
            onClick={() => reindexRepo.mutate(r.id)}
          >
            Re-index
          </Button>
        </StopRowClick>
      ),
    },
  ];

  const deadJobColumns: Column<DeadJob>[] = [
    {
      id: "id",
      header: "ID",
      sortValue: (j) => j.id,
      cell: (j) => <span className="font-mono text-fg-muted">#{j.id}</span>,
    },
    {
      id: "kind",
      header: "Kind",
      sortValue: (j) => j.kind,
      cell: (j) => <Badge mono>{j.kind}</Badge>,
    },
    {
      id: "attempts",
      header: "Attempts",
      cell: (j) => (
        <span className="font-mono text-fg-muted tabular">
          {j.attempts}/{j.max_attempts}
        </span>
      ),
    },
    {
      id: "error",
      header: "Last Error",
      cell: (j) => (
        <Tooltip content={j.last_error}>
          <span className="block max-w-md truncate font-mono text-xs text-danger-fg">
            {j.last_error || "—"}
          </span>
        </Tooltip>
      ),
    },
    {
      id: "finished",
      header: "Finished",
      hideBelow: "md",
      sortValue: (j) => j.finished_at ?? "",
      cell: (j) => <Timestamp iso={j.finished_at} className="text-fg-muted" />,
    },
    {
      id: "action",
      header: "Action",
      align: "right",
      cell: (j) => (
        <Button
          size="xs"
          icon={RotateCcw}
          loading={retryJob.isPending && retryJob.variables === j.id}
          disabledReason={adminReason}
          onClick={() => retryJob.mutate(j.id)}
        >
          Retry
        </Button>
      ),
    },
  ];

  const onExportRepos = () => {
    exportCsv(`${data.installation.account_login}-repositories`, filteredRepos, [
      { header: "repository", value: (r) => r.full_name },
      { header: "default_branch", value: (r) => r.default_branch },
      { header: "active", value: (r) => r.is_active },
      { header: "tasks_enabled", value: (r) => r.task_enabled },
      { header: "embedding_status", value: (r) => r.embedding_status },
      { header: "indexed_files", value: (r) => r.indexed_files },
      { header: "embedding_model", value: (r) => r.embedding_model },
    ]);
    toast.success("Exported repositories CSV");
  };

  const onExportDeadJobs = () => {
    exportCsv(`${data.installation.account_login}-dead-jobs`, data.dead_jobs, [
      { header: "id", value: (j) => j.id },
      { header: "kind", value: (j) => j.kind },
      { header: "attempts", value: (j) => j.attempts },
      { header: "max_attempts", value: (j) => j.max_attempts },
      { header: "last_error", value: (j) => j.last_error },
      { header: "finished_at", value: (j) => j.finished_at },
    ]);
    toast.success("Exported dead jobs CSV");
  };

  const handleRetryAllDead = async () => {
    const ok = await confirm({
      title: `Retry all ${data.queue.dead} dead job(s)?`,
      description:
        "All dead jobs for this installation will be re-queued from attempt 0. Ensure the underlying cause is resolved first.",
      confirmLabel: "Retry all dead jobs",
      tone: "warning",
    });
    if (ok) retryAllDead.mutate();
  };

  return (
    <div className="space-y-6">
      <PageHeader
        title={data.installation.account_login}
        description={`Monthly spend, token telemetry (${windowVal}), code index status, and queue health`}
        meta={<StatusBadge status={data.effective.review_mode} />}
        actions={
          <>
            <SegmentedControl
              aria-label="Telemetry time window"
              value={windowVal}
              onChange={(v) => setParam("window", v, "30d")}
              options={WINDOWS}
            />
            <Button
              icon={RefreshCw}
              loading={overviewQuery.isFetching}
              onClick={() => void overviewQuery.refetch()}
            >
              Refresh
            </Button>
          </>
        }
      />

      {overviewQuery.error && (
        <Banner tone="danger" title="Refresh error">
          {getErrorMessage(overviewQuery.error)}
        </Banner>
      )}

      {hasAttention && (
        <div className="grid grid-cols-1 gap-3 rounded-xl border border-warning/30 bg-warning/8 p-3.5 sm:grid-cols-2 lg:grid-cols-4">
          <Link
            to="/tasks?status=running"
            className="flex items-center justify-between rounded-lg border border-border bg-surface px-3.5 py-2.5 text-[13px] transition-colors hover:border-info/50"
          >
            <span className="text-fg-muted">Active Sandboxes</span>
            <span className="font-mono font-semibold text-info-fg tabular">
              {att.active_sandboxes}
            </span>
          </Link>
          <Link
            to="/reviews?status=failed"
            className="flex items-center justify-between rounded-lg border border-border bg-surface px-3.5 py-2.5 text-[13px] transition-colors hover:border-danger/50"
          >
            <span className="flex items-center gap-1.5 text-fg-muted">
              {att.failed_reviews > 0 && (
                <AlertTriangle className="h-3.5 w-3.5 text-danger-fg" aria-hidden />
              )}
              Failed PR Reviews
            </span>
            <span
              className={`font-mono font-semibold tabular ${
                att.failed_reviews > 0 ? "text-danger-fg" : "text-fg-subtle"
              }`}
            >
              {att.failed_reviews}
            </span>
          </Link>
          <Link
            to="/tasks?status=failed"
            className="flex items-center justify-between rounded-lg border border-border bg-surface px-3.5 py-2.5 text-[13px] transition-colors hover:border-danger/50"
          >
            <span className="flex items-center gap-1.5 text-fg-muted">
              {att.failed_tasks > 0 && (
                <AlertTriangle className="h-3.5 w-3.5 text-danger-fg" aria-hidden />
              )}
              Failed / Exhausted Tasks
            </span>
            <span
              className={`font-mono font-semibold tabular ${
                att.failed_tasks > 0 ? "text-danger-fg" : "text-fg-subtle"
              }`}
            >
              {att.failed_tasks}
            </span>
          </Link>
          <a
            href="#dead-jobs"
            className="flex items-center justify-between rounded-lg border border-border bg-surface px-3.5 py-2.5 text-[13px] transition-colors hover:border-danger/50"
          >
            <span className="text-fg-muted">Dead Jobs</span>
            <span
              className={`font-mono font-semibold tabular ${
                att.dead_jobs > 0 ? "text-danger-fg" : "text-fg-subtle"
              }`}
            >
              {att.dead_jobs}
            </span>
          </a>
        </div>
      )}

      {/* Top KPI Cards */}
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <Card className="p-5">
          <div className="flex items-center justify-between text-xs font-medium text-fg-muted">
            <span>Monthly Spend</span>
            {data.spend.over_ceiling && <StatusBadge status="budget_exceeded" />}
          </div>
          <div className="mt-2 font-mono text-2xl font-semibold text-fg tabular">
            {fmtUsd(data.spend.spend_usd)}{" "}
            <span className="text-xs font-normal text-fg-subtle">
              / {fmtUsd(data.spend.ceiling_usd)}
            </span>
          </div>
          <div className="mt-3 h-2 w-full overflow-hidden rounded-full bg-surface-3">
            <div className={`h-full transition-all ${spendBar}`} style={{ width: `${spendPct}%` }} />
          </div>
          {data.previous_period && (
            <div className="mt-2 flex items-center justify-between text-xs text-fg-subtle">
              <span>Window spend</span>
              <DeltaPill
                curr={toNumber(data.tasks.total_cost_usd) + toNumber(data.reviews.total_cost_usd)}
                prev={toNumber(data.previous_period.spend_usd)}
              />
            </div>
          )}
        </Card>

        <Link
          to="/tasks"
          className="block rounded-xl border border-border bg-surface p-5 shadow-card transition-colors hover:border-border-strong"
        >
          <div className="flex items-center justify-between text-xs font-medium text-fg-muted">
            <span>Cost per Task & PR ({windowVal})</span>
            {data.previous_period && (
              <DeltaPill curr={data.tasks.total_tasks} prev={data.previous_period.tasks_count} />
            )}
          </div>
          <div className="mt-2 font-mono text-2xl font-semibold text-fg tabular">
            {fmtUsd(data.tasks.avg_cost_per_task_usd, 3)}{" "}
            <span className="text-xs font-normal text-fg-subtle">/ task</span>
          </div>
          <div className="mt-2 font-mono text-xs text-fg-muted tabular">
            {fmtUsd(data.reviews.avg_cost_per_review_usd, 3)} / review ·{" "}
            {fmtNum(data.reviews.total_reviews)} reviews · {fmtNum(data.tasks.total_tasks)} tasks
          </div>
        </Link>

        <Card className="p-5">
          <div className="text-xs font-medium text-fg-muted">Prompt-Cache Hit Rate</div>
          <div className="mt-2 font-mono text-2xl font-semibold text-success-fg tabular">
            {fmtPct(data.spend.cache_hit_rate)}
          </div>
          <div className="mt-2 font-mono text-xs text-fg-muted tabular">
            Runs ({windowVal}): {fmtPct(data.tasks.runs.cache_hit_rate)} ·{" "}
            {fmtNum(data.tasks.runs.calls)} calls
          </div>
        </Card>

        <Link
          to="/tasks?status=running"
          className="block rounded-xl border border-border bg-surface p-5 shadow-card transition-colors hover:border-border-strong"
        >
          <div className="text-xs font-medium text-fg-muted">Queue & Sandboxes</div>
          <div className="mt-2 font-mono text-2xl font-semibold text-fg tabular">
            {data.tasks.runs.active_sandboxes}{" "}
            <span className="text-xs font-normal text-fg-subtle">active sandboxes</span>
          </div>
          <div className="mt-2 font-mono text-xs text-fg-muted tabular">
            Pending: {data.queue.pending} · Running: {data.queue.running} · Dead:{" "}
            <span className={data.queue.dead > 0 ? "font-semibold text-danger-fg" : ""}>
              {data.queue.dead}
            </span>
          </div>
        </Link>
      </div>

      {/* 30-day Spend Trend & Forecast */}
      {data.daily_spend && data.daily_spend.length > 0 && (
        <Card className="p-5">
          <SpendSparkline
            points={data.daily_spend}
            ceiling={ceilVal}
            monthlySpend={spendVal}
          />
        </Card>
      )}

      {/* Token Breakdown */}
      <Card>
        <CardHeader
          title={`Task Run Token Breakdown (${windowVal})`}
          description="Uncached vs cached input, visible vs thinking output, and monthly embedding usage"
          actions={
            <Tooltip content={fmtNum(data.spend.embedding_tokens)}>
              <span className="font-mono text-xs text-fg-muted" tabIndex={0}>
                Monthly embeddings: {fmtCompact(data.spend.embedding_tokens)}
              </span>
            </Tooltip>
          }
        />
        <CardBody>
          <TokenBreakdownBar
            uncachedInput={data.tasks.runs.uncached_input_tokens}
            cachedInput={data.tasks.runs.cached_input_tokens}
            visibleOutput={data.tasks.runs.visible_output_tokens}
            thinking={data.tasks.runs.thinking_tokens}
            embedding={data.spend.embedding_tokens}
            calls={data.tasks.runs.calls}
            cacheHitRate={data.tasks.runs.cache_hit_rate}
          />
        </CardBody>
      </Card>

      {/* Code Index Status */}
      <Card>
        <CardHeader
          title={`Repositories & Code Index (${filteredRepos.length}/${data.repositories.length})`}
          description="Code memory embeddings used for PR reviews and task Related Files context"
          actions={
            <>
              <SearchInput
                value={repoQuery}
                onChange={(v) => setParam("repo_q", v)}
                placeholder="Search repo…"
              />
              <Select
                controlSize="sm"
                aria-label="Filter repositories"
                value={repoFilter}
                onChange={(e) => setParam("repo_filter", e.target.value, "all")}
                className="w-44"
              >
                <option value="all">All repos</option>
                <option value="ready">Indexed (ready)</option>
                <option value="unindexed">Unindexed / pending</option>
                <option value="tasks">Tasks enabled</option>
              </Select>
              {pendingRepoCount > 0 && (
                <Button
                  size="sm"
                  icon={RefreshCw}
                  loading={reindexPending.isPending}
                  disabledReason={adminReason}
                  onClick={() => reindexPending.mutate()}
                >
                  Re-index Pending ({pendingRepoCount})
                </Button>
              )}
              <Button size="sm" icon={Download} onClick={onExportRepos} disabled={!filteredRepos.length}>
                CSV
              </Button>
            </>
          }
        />
        <DataTable
          caption="Repositories and code index status"
          rows={filteredRepos}
          columns={repoColumns}
          rowKey={(r) => r.id}
          maxHeight="24rem"
          empty={
            <EmptyState
              compact
              title="No repositories match"
              description="Adjust your search or status filter to see repositories."
            />
          }
        />
      </Card>

      {/* Dead Jobs */}
      <Card id="dead-jobs">
        <CardHeader
          title="Dead Jobs"
          description="Jobs that exhausted retries; retry individually or in bulk after fixing the root cause"
          actions={
            <>
              <span className="font-mono text-xs text-fg-muted">
                {data.queue.dead} total ({data.dead_jobs.length} shown)
              </span>
              {data.queue.dead > 0 && (
                <Button
                  size="sm"
                  variant="danger-soft"
                  icon={RotateCcw}
                  loading={retryAllDead.isPending}
                  disabledReason={adminReason}
                  onClick={() => void handleRetryAllDead()}
                >
                  Retry All Dead
                </Button>
              )}
              <Button
                size="sm"
                icon={Download}
                onClick={onExportDeadJobs}
                disabled={!data.dead_jobs.length}
              >
                CSV
              </Button>
            </>
          }
        />
        <DataTable
          caption="Dead queue jobs"
          rows={data.dead_jobs}
          columns={deadJobColumns}
          rowKey={(j) => j.id}
          empty={
            <EmptyState
              compact
              title="No dead jobs"
              description="The job queue is healthy with zero exhausted retries."
            />
          }
        />
      </Card>
    </div>
  );
}
