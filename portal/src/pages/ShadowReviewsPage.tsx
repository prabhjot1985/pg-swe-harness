import { useCallback, useEffect, useState } from "react";
import { CheckCircle2, Rocket, Sparkles } from "lucide-react";
import { api, fmtPct, fmtUsd, ShadowReport, ShadowReview } from "../api/client";
import { EmptyState } from "../components/EmptyState";
import { StatusBadge } from "../components/StatusBadge";
import { useAuth } from "../context/AuthContext";

export function ShadowReviewsPage() {
  const { selectedId } = useAuth();
  const [report, setReport] = useState<ShadowReport | null>(null);
  const [reviews, setReviews] = useState<ShadowReview[]>([]);
  const [unlabeledOnly, setUnlabeledOnly] = useState(false);
  const [notes, setNotes] = useState<Record<string, string>>({});
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!selectedId) return;
    setError(null);
    try {
      const [rep, rev] = await Promise.all([
        api.shadowReport(selectedId),
        api.listShadowReviews(selectedId, unlabeledOnly),
      ]);
      setReport(rep);
      setReviews(rev.reviews);
    } catch (err: any) {
      setError(err?.message || "Failed to load shadow reviews");
    }
  }, [selectedId, unlabeledOnly]);

  useEffect(() => {
    void load();
  }, [load]);

  async function onLabel(
    reviewId: number,
    findingId: string,
    verdict: "valid" | "invalid" | "nit"
  ) {
    if (!selectedId) return;
    const key = `${reviewId}:${findingId}`;
    setBusyKey(key);
    try {
      await api.labelFinding(selectedId, reviewId, findingId, {
        verdict,
        note: notes[key]?.trim() || undefined,
      });
      await load();
    } catch (err: any) {
      setError(err?.message || "Failed to save label");
    } finally {
      setBusyKey(null);
    }
  }

  async function onPromoteLive() {
    if (!selectedId) return;
    setBusyKey("promote");
    try {
      await api.promoteLive(selectedId);
      await load();
    } catch (err: any) {
      setError(err?.message || "Failed to promote to live");
    } finally {
      setBusyKey(null);
    }
  }

  if (!selectedId) {
    return (
      <EmptyState
        title="No installation selected"
        description="Select an installation to label shadow review findings and inspect readiness."
      />
    );
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-semibold text-zinc-100">Shadow Reviews & Readiness</h1>
          <p className="text-xs text-zinc-400">
            Label shadow findings as valid, invalid, or nit to measure precision before promoting to
            live
          </p>
        </div>
        <label className="flex items-center gap-2 rounded-lg border border-zinc-800 bg-zinc-900 px-3 py-1.5 text-xs text-zinc-300">
          <input
            type="checkbox"
            checked={unlabeledOnly}
            onChange={(e) => setUnlabeledOnly(e.target.checked)}
            className="h-3.5 w-3.5 rounded border-zinc-600 bg-zinc-950 text-emerald-500"
          />
          Unlabeled only
        </label>
      </div>

      {error && (
        <div className="rounded-lg border border-rose-500/30 bg-rose-500/10 px-4 py-2 text-xs text-rose-300">
          {error}
        </div>
      )}

      {report && (
        <div
          className={`rounded-xl border p-5 ${
            report.ready
              ? "border-emerald-500/30 bg-emerald-500/10"
              : "border-zinc-800 bg-zinc-900"
          }`}
        >
          <div className="flex flex-wrap items-center justify-between gap-4">
            <div className="space-y-1">
              <div className="flex items-center gap-2">
                {report.ready ? (
                  <CheckCircle2 className="h-4 w-4 text-emerald-400" />
                ) : (
                  <Sparkles className="h-4 w-4 text-amber-400" />
                )}
                <span className="text-sm font-semibold text-zinc-100">
                  {report.ready ? "Ready for Live Mode" : "Shadow Week In Progress"}
                </span>
                <StatusBadge status={report.review_mode} />
              </div>
              <p className="font-mono text-xs text-zinc-400">
                Targets: ≥ {report.targets.min_days} days · ≥ {report.targets.min_labeled}{" "}
                labeled · precision ≥ {fmtPct(report.targets.precision)}
              </p>
            </div>
            {report.review_mode !== "live" && (
              <button
                onClick={() => void onPromoteLive()}
                disabled={busyKey === "promote"}
                className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-emerald-500 disabled:opacity-50"
              >
                <Rocket className="h-3.5 w-3.5" />
                Promote to Live
              </button>
            )}
          </div>

          {report.configs.length > 0 && (
            <div className="mt-4 overflow-x-auto rounded-lg border border-zinc-800 bg-zinc-950/70">
              <table className="w-full text-left text-xs">
                <thead className="text-zinc-400">
                  <tr className="border-b border-zinc-800">
                    <th className="px-4 py-2 font-medium">Config</th>
                    <th className="px-3 py-2 font-medium">Reviews</th>
                    <th className="px-3 py-2 font-medium">Days</th>
                    <th className="px-3 py-2 font-medium">Labeled</th>
                    <th className="px-3 py-2 font-medium">Valid / Invalid / Nit</th>
                    <th className="px-3 py-2 font-medium">Precision</th>
                    <th className="px-3 py-2 font-medium">Cost / Review</th>
                    <th className="px-4 py-2 font-medium">Status</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-zinc-800">
                  {report.configs.map((c) => (
                    <tr key={`${c.prompt_version}:${c.model}`}>
                      <td className="px-4 py-2.5 font-mono text-zinc-200">
                        {c.model} · {c.prompt_version}
                        {c.current ? " (active)" : ""}
                      </td>
                      <td className="px-3 py-2.5 font-mono">{c.reviews}</td>
                      <td className="px-3 py-2.5 font-mono">{c.days}</td>
                      <td className="px-3 py-2.5 font-mono">
                        {c.labeled}/{c.findings}
                      </td>
                      <td className="px-3 py-2.5 font-mono">
                        {c.valid} / {c.invalid} / {c.nit}
                      </td>
                      <td className="px-3 py-2.5 font-mono text-emerald-300">
                        {fmtPct(c.precision)}
                      </td>
                      <td className="px-3 py-2.5 font-mono">{fmtUsd(c.cost_per_review_usd, 4)}</td>
                      <td className="px-4 py-2.5">
                        {c.ready ? (
                          <StatusBadge status="ready" />
                        ) : (
                          <span className="text-[11px] text-amber-300">
                            {c.blockers.join("; ")}
                          </span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {reviews.length === 0 ? (
        <EmptyState
          title="No shadow reviews found"
          description="Open PRs while review.mode is set to shadow to inspect and label findings here."
        />
      ) : (
        <div className="space-y-4">
          {reviews.map((rv) => (
            <div key={rv.review_id} className="rounded-xl border border-zinc-800 bg-zinc-900 p-5">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-zinc-800 pb-3">
                <div>
                  <div className="text-sm font-semibold text-zinc-100">
                    {rv.repo} #{rv.pr_number} · {rv.title}
                  </div>
                  <div className="mt-0.5 font-mono text-xs text-zinc-400">
                    Review #{rv.review_id} · {rv.model} · {rv.head_sha.slice(0, 10)} ·{" "}
                    {fmtUsd(rv.cost_usd, 4)}
                  </div>
                </div>
                <span className="font-mono text-xs text-zinc-400">
                  {rv.findings.length} findings
                </span>
              </div>

              <div className="mt-4 space-y-3">
                {rv.findings.length === 0 ? (
                  <div className="text-xs text-zinc-500">Clean review (0 findings).</div>
                ) : (
                  rv.findings.map((f) => {
                    const key = `${rv.review_id}:${f.finding_id}`;
                    return (
                      <div
                        key={f.finding_id}
                        className="rounded-lg border border-zinc-800 bg-zinc-950/70 p-4"
                      >
                        <div className="flex flex-wrap items-start justify-between gap-3">
                          <div className="space-y-1">
                            <div className="flex flex-wrap items-center gap-2">
                              <StatusBadge status={f.severity} />
                              <span className="rounded bg-zinc-800 px-1.5 py-0.5 font-mono text-[11px] text-zinc-300">
                                {f.category}
                              </span>
                              <span className="font-mono text-xs text-zinc-400">
                                {f.file}:{f.line_start}-{f.line_end}
                              </span>
                              {f.label && <StatusBadge status={f.label.verdict} />}
                            </div>
                            <div className="text-sm font-medium text-zinc-100">{f.title}</div>
                            {f.body && (
                              <p className="whitespace-pre-wrap text-xs leading-relaxed text-zinc-300">
                                {f.body}
                              </p>
                            )}
                          </div>

                          <div className="flex shrink-0 flex-col items-end gap-2">
                            <div className="flex items-center gap-1.5">
                              {(["valid", "invalid", "nit"] as const).map((verdict) => (
                                <button
                                  key={verdict}
                                  onClick={() => void onLabel(rv.review_id, f.finding_id, verdict)}
                                  disabled={busyKey === key}
                                  className={`rounded-md border px-2.5 py-1 text-xs font-medium capitalize transition ${
                                    f.label?.verdict === verdict
                                      ? "border-emerald-400 bg-emerald-500/20 text-emerald-200"
                                      : "border-zinc-700 bg-zinc-900 text-zinc-300 hover:bg-zinc-800"
                                  }`}
                                >
                                  {verdict}
                                </button>
                              ))}
                            </div>
                            <input
                              type="text"
                              placeholder="Optional note..."
                              value={notes[key] ?? f.label?.note ?? ""}
                              onChange={(e) =>
                                setNotes((prev) => ({ ...prev, [key]: e.target.value }))
                              }
                              className="w-48 rounded border border-zinc-800 bg-zinc-900 px-2 py-1 text-[11px] text-zinc-200 placeholder-zinc-600 focus:border-emerald-500 focus:outline-none"
                            />
                          </div>
                        </div>
                      </div>
                    );
                  })
                )}
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
