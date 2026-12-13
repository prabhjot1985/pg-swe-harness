import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ChevronDown,
  ChevronRight,
  Download,
  ExternalLink,
  GitPullRequest,
  RefreshCw,
  RotateCcw,
} from "lucide-react";
import { useSearchParams } from "react-router-dom";
import { toast } from "sonner";
import { api, fmtUsd, PullRequestReviewRow } from "../api/client";
import { useAuth } from "../context/AuthContext";
import { exportCsv } from "../lib/export";
import {
  Badge,
  Button,
  Card,
  EmptyState,
  getErrorMessage,
  PageHeader,
  Pagination,
  QueryError,
  SearchInput,
  Select,
  SkeletonCard,
  StatusBadge,
  statusLabel,
  Timestamp,
} from "../ui";

const PR_STATUSES = ["", "pending", "processing", "completed", "failed", "skipped", "closed"];
const PAGE_SIZE = 50;

export function ReviewsPage() {
  const { selectedId, can } = useAuth();
  const qc = useQueryClient();
  const [searchParams, setSearchParams] = useSearchParams();

  const statusFilter = searchParams.get("status") || "";
  const urlQ = searchParams.get("q") || "";
  const offset = Math.max(0, Number(searchParams.get("offset") || 0) || 0);

  const [searchInput, setSearchInput] = useState(urlQ);
  const [expanded, setExpanded] = useState<Record<number, boolean>>({});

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

  const reviewsQuery = useQuery({
    queryKey: ["reviews", selectedId, statusFilter, urlQ, offset],
    queryFn: () =>
      api.listReviews(selectedId!, {
        status: statusFilter || undefined,
        q: urlQ || undefined,
        offset,
        limit: PAGE_SIZE,
      }),
    enabled: !!selectedId,
  });

  const rerunMut = useMutation({
    mutationFn: (row: PullRequestReviewRow) =>
      api.rerunReview(selectedId!, row.repo_id, row.pr_number),
    onSuccess: (_res, row) => {
      toast.success(`Queued review rerun for ${row.repo}#${row.pr_number}`);
      void qc.invalidateQueries({ queryKey: ["reviews", selectedId] });
    },
    onError: (err) => toast.error(getErrorMessage(err, "Failed to rerun review")),
  });

  const setFilterParams = (updates: Record<string, string | null>) => {
    const next = new URLSearchParams(searchParams);
    for (const [k, v] of Object.entries(updates)) {
      if (!v) next.delete(k);
      else next.set(k, v);
    }
    setSearchParams(next, { replace: true });
  };

  const rows = reviewsQuery.data?.reviews ?? [];
  const total = reviewsQuery.data?.total ?? 0;
  const isAdmin = can("admin");
  const adminReason = isAdmin ? null : "Requires admin role for this installation";

  const onExport = () => {
    exportCsv("pr-reviews", rows, [
      { header: "repo", value: (r) => r.repo },
      { header: "pr_number", value: (r) => r.pr_number },
      { header: "title", value: (r) => r.title },
      { header: "status", value: (r) => r.status },
      { header: "mode", value: (r) => (r.is_shadow ? "shadow" : "live") },
      { header: "model", value: (r) => r.model },
      { header: "findings_count", value: (r) => r.findings?.length ?? 0 },
      { header: "cost_usd", value: (r) => r.cost_usd },
      { header: "updated_at", value: (r) => r.updated_at },
    ]);
    toast.success("Exported PR reviews CSV");
  };

  if (!selectedId) {
    return (
      <EmptyState
        icon={GitPullRequest}
        title="No installation selected"
        description="Select an installation in the sidebar to inspect pull request reviews."
      />
    );
  }

  return (
    <div className="space-y-5">
      <PageHeader
        title="PR Reviews"
        description={`In-flight, completed (live & shadow), and failed automated PR reviews (${total} matching)`}
        actions={
          <>
            <SearchInput
              value={searchInput}
              onChange={setSearchInput}
              placeholder="Search repo, #PR, or title…"
            />
            <Select
              controlSize="sm"
              aria-label="Filter by review status"
              value={statusFilter}
              onChange={(e) => setFilterParams({ status: e.target.value || null, offset: null })}
              className="w-40"
            >
              {PR_STATUSES.map((s) => (
                <option key={s || "all"} value={s}>
                  {s ? statusLabel(s) : "All statuses"}
                </option>
              ))}
            </Select>
            <Button
              size="sm"
              icon={RefreshCw}
              loading={reviewsQuery.isFetching}
              onClick={() => void reviewsQuery.refetch()}
            >
              Refresh
            </Button>
            <Button size="sm" icon={Download} onClick={onExport} disabled={!rows.length}>
              CSV
            </Button>
          </>
        }
      />

      {reviewsQuery.isLoading && !reviewsQuery.data ? (
        <SkeletonCard rows={5} />
      ) : reviewsQuery.error && !reviewsQuery.data ? (
        <QueryError error={reviewsQuery.error} onRetry={() => void reviewsQuery.refetch()} />
      ) : rows.length === 0 ? (
        <EmptyState
          icon={GitPullRequest}
          title="No pull request reviews match"
          description="Open or update a pull request on an installed repository, or broaden your search/status filter."
        />
      ) : (
        <div className="space-y-3">
          {rows.map((r) => {
            const findings = r.findings ?? [];
            const isOpen = !!expanded[r.pull_request_id];
            const errText = r.error || r.job_last_error;
            return (
              <Card key={r.pull_request_id} className="p-5">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0 space-y-1.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <a
                        href={`https://github.com/${r.repo}/pull/${r.pr_number}`}
                        target="_blank"
                        rel="noreferrer noopener"
                        className="inline-flex items-center gap-1 font-mono text-xs font-semibold text-accent-fg hover:underline"
                      >
                        {r.repo}#{r.pr_number}
                        <ExternalLink className="h-3 w-3" aria-hidden />
                      </a>
                      <StatusBadge status={r.status} />
                      {r.is_shadow != null && (
                        <StatusBadge status={r.is_shadow ? "shadow" : "live"} />
                      )}
                      {r.is_agent_authored && <Badge tone="info">Agent-authored</Badge>}
                      {r.job_status && r.job_status !== "done" && (
                        <span className="font-mono text-xs text-fg-subtle">
                          job #{r.job_id}: {r.job_status} ({r.job_attempts}/{r.job_max_attempts})
                        </span>
                      )}
                    </div>
                    <div className="text-[15px] font-medium text-fg">
                      {r.title || `Pull Request #${r.pr_number}`}
                    </div>
                    <div className="flex flex-wrap items-center gap-2 font-mono text-xs text-fg-subtle">
                      <span>head {r.head_sha.slice(0, 10)}</span>
                      <span>→ {r.base_ref}</span>
                      {r.model && (
                        <>
                          <span>·</span>
                          <span>{r.model}</span>
                        </>
                      )}
                      {r.cost_usd != null && (
                        <>
                          <span>·</span>
                          <span className="tabular">{fmtUsd(r.cost_usd, 4)}</span>
                        </>
                      )}
                      <span>·</span>
                      <span>
                        updated <Timestamp iso={r.updated_at} />
                      </span>
                    </div>
                  </div>

                  <div className="flex shrink-0 items-center gap-2">
                    {findings.length > 0 && (
                      <Button
                        size="sm"
                        icon={isOpen ? ChevronDown : ChevronRight}
                        aria-expanded={isOpen}
                        onClick={() =>
                          setExpanded((prev) => ({
                            ...prev,
                            [r.pull_request_id]: !prev[r.pull_request_id],
                          }))
                        }
                      >
                        {findings.length} finding{findings.length === 1 ? "" : "s"}
                      </Button>
                    )}
                    {r.status !== "closed" && (
                      <Button
                        size="sm"
                        icon={RotateCcw}
                        loading={
                          rerunMut.isPending &&
                          rerunMut.variables?.pull_request_id === r.pull_request_id
                        }
                        disabledReason={adminReason}
                        onClick={() => rerunMut.mutate(r)}
                      >
                        Rerun Review
                      </Button>
                    )}
                  </div>
                </div>

                {errText && (
                  <div className="mt-3 rounded-lg border border-danger/30 bg-danger/8 px-3 py-2 font-mono text-xs text-danger-fg">
                    {errText}
                  </div>
                )}

                {isOpen && findings.length > 0 && (
                  <div className="mt-4 space-y-2.5 border-t border-border pt-4">
                    {findings.map((f) => (
                      <div
                        key={f.finding_id}
                        className="rounded-lg border border-border bg-surface-2/50 p-3.5"
                      >
                        <div className="flex flex-wrap items-center gap-2">
                          <StatusBadge status={f.severity} />
                          <Badge mono>{f.category}</Badge>
                          <span className="font-mono text-xs text-fg-muted">
                            {f.file}:{f.line_start}-{f.line_end}
                          </span>
                        </div>
                        <div className="mt-1.5 text-sm font-medium text-fg">{f.title}</div>
                        {f.body && (
                          <p className="mt-1 whitespace-pre-wrap text-xs leading-relaxed text-fg-muted">
                            {f.body}
                          </p>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </Card>
            );
          })}
        </div>
      )}

      <Card>
        <Pagination
          total={total}
          offset={offset}
          limit={PAGE_SIZE}
          count={rows.length}
          noun="reviews"
          onPageChange={(nextOffset) =>
            setFilterParams({ offset: nextOffset > 0 ? String(nextOffset) : null })
          }
        />
      </Card>
    </div>
  );
}
