import { useCallback, useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { ChevronDown, ChevronRight, ExternalLink, RefreshCw, RotateCcw } from "lucide-react";
import { api, fmtRelative, fmtUsd, PullRequestReviewRow } from "../api/client";
import { EmptyState } from "../components/EmptyState";
import { Pagination } from "../components/Pagination";
import { StatusBadge } from "../components/StatusBadge";
import { useAuth } from "../context/AuthContext";

const PR_STATUSES = ["", "pending", "processing", "completed", "failed", "skipped", "closed"];
const PAGE_SIZE = 50;

export function ReviewsPage() {
  const { selectedId } = useAuth();
  const [searchParams, setSearchParams] = useSearchParams();
  const [rows, setRows] = useState<PullRequestReviewRow[]>([]);
  const [total, setTotal] = useState(0);
  const [statusFilter, setStatusFilter] = useState(() => searchParams.get("status") || "");
  const [searchInput, setSearchInput] = useState(() => searchParams.get("q") || "");
  const [debouncedQ, setDebouncedQ] = useState(() => searchParams.get("q") || "");
  const [offset, setOffset] = useState(0);
  const [expanded, setExpanded] = useState<Record<number, boolean>>({});
  const [loading, setLoading] = useState(false);
  const [busyPr, setBusyPr] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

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
      const res = await api.listReviews(selectedId, {
        status: statusFilter || undefined,
        q: debouncedQ || undefined,
        offset,
        limit: PAGE_SIZE,
      });
      setRows(res.reviews);
      setTotal(res.total);
    } catch (err: any) {
      setError(err?.message || "Failed to load PR reviews");
    } finally {
      setLoading(false);
    }
  }, [selectedId, statusFilter, debouncedQ, offset]);

  useEffect(() => {
    void load();
  }, [load]);

  async function onRerun(row: PullRequestReviewRow) {
    if (!selectedId) return;
    setBusyPr(row.pull_request_id);
    setError(null);
    try {
      await api.rerunReview(selectedId, row.repo_id, row.pr_number);
      await load();
    } catch (err: any) {
      setError(err?.message || "Failed to rerun review");
    } finally {
      setBusyPr(null);
    }
  }

  if (!selectedId) {
    return (
      <EmptyState
        title="No installation selected"
        description="Select an installation in the sidebar to inspect pull request reviews."
      />
    );
  }

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-semibold text-zinc-100">PR Reviews</h1>
          <p className="text-xs text-zinc-400">
            In-flight, completed (live & shadow), and failed automated PR reviews ({total} matching)
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <input
            type="text"
            value={searchInput}
            onChange={(e) => setSearchInput(e.target.value)}
            placeholder="Search repo, #PR, or title..."
            className="w-52 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs text-zinc-100 placeholder-zinc-500 focus:border-emerald-500 focus:outline-none"
          />
          <select
            value={statusFilter}
            onChange={(e) => {
              setStatusFilter(e.target.value);
              setOffset(0);
            }}
            className="rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs text-zinc-100 focus:border-emerald-500 focus:outline-none"
          >
            {PR_STATUSES.map((s) => (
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

      {rows.length === 0 ? (
        <EmptyState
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
              <div
                key={r.pull_request_id}
                className="rounded-xl border border-zinc-800 bg-zinc-900 p-4"
              >
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <a
                        href={`https://github.com/${r.repo}/pull/${r.pr_number}`}
                        target="_blank"
                        rel="noreferrer"
                        className="inline-flex items-center gap-1 font-mono text-xs font-semibold text-emerald-400 hover:underline"
                      >
                        {r.repo}#{r.pr_number}
                        <ExternalLink className="h-3 w-3" />
                      </a>
                      <StatusBadge status={r.status} />
                      {r.is_shadow != null && (
                        <StatusBadge status={r.is_shadow ? "shadow" : "live"} />
                      )}
                      {r.is_agent_authored && (
                        <span className="rounded bg-sky-500/15 px-1.5 py-0.5 text-[10px] font-medium text-sky-300">
                          agent-authored
                        </span>
                      )}
                      {r.job_status && r.job_status !== "done" && (
                        <span className="font-mono text-[11px] text-zinc-400">
                          job #{r.job_id}: {r.job_status} ({r.job_attempts}/{r.job_max_attempts})
                        </span>
                      )}
                    </div>
                    <div className="text-sm font-medium text-zinc-100">
                      {r.title || `Pull Request #${r.pr_number}`}
                    </div>
                    <div className="flex flex-wrap items-center gap-2 font-mono text-[11px] text-zinc-400">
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
                          <span>{fmtUsd(r.cost_usd, 4)}</span>
                        </>
                      )}
                      <span>·</span>
                      <span>updated {fmtRelative(r.updated_at)}</span>
                    </div>
                  </div>

                  <div className="flex shrink-0 items-center gap-2">
                    {findings.length > 0 && (
                      <button
                        onClick={() =>
                          setExpanded((prev) => ({
                            ...prev,
                            [r.pull_request_id]: !prev[r.pull_request_id],
                          }))
                        }
                        className="inline-flex items-center gap-1 rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 text-xs font-medium text-zinc-200 hover:bg-zinc-800"
                      >
                        {isOpen ? (
                          <ChevronDown className="h-3.5 w-3.5" />
                        ) : (
                          <ChevronRight className="h-3.5 w-3.5" />
                        )}
                        {findings.length} finding{findings.length === 1 ? "" : "s"}
                      </button>
                    )}
                    {r.status !== "closed" && (
                      <button
                        onClick={() => void onRerun(r)}
                        disabled={busyPr === r.pull_request_id}
                        className="inline-flex items-center gap-1 rounded-lg border border-zinc-700 bg-zinc-800 px-2.5 py-1.5 text-xs font-medium text-zinc-100 hover:bg-zinc-700 disabled:opacity-50"
                      >
                        <RotateCcw className="h-3.5 w-3.5" />
                        Rerun Review
                      </button>
                    )}
                  </div>
                </div>

                {errText && (
                  <div className="mt-3 rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 font-mono text-xs text-rose-300">
                    {errText}
                  </div>
                )}

                {isOpen && findings.length > 0 && (
                  <div className="mt-3 space-y-2 border-t border-zinc-800 pt-3">
                    {findings.map((f) => (
                      <div
                        key={f.finding_id}
                        className="rounded-lg border border-zinc-800 bg-zinc-950/70 p-3"
                      >
                        <div className="flex flex-wrap items-center gap-2">
                          <StatusBadge status={f.severity} />
                          <span className="rounded bg-zinc-800 px-1.5 py-0.5 font-mono text-[11px] text-zinc-300">
                            {f.category}
                          </span>
                          <span className="font-mono text-xs text-zinc-400">
                            {f.file}:{f.line_start}-{f.line_end}
                          </span>
                        </div>
                        <div className="mt-1 text-xs font-medium text-zinc-100">{f.title}</div>
                        {f.body && (
                          <p className="mt-1 whitespace-pre-wrap text-xs text-zinc-400">{f.body}</p>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}

      <Pagination
        total={total}
        offset={offset}
        limit={PAGE_SIZE}
        count={rows.length}
        onPageChange={setOffset}
      />
    </div>
  );
}
