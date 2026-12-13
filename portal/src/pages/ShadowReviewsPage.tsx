import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, Eye, Rocket, Sparkles } from "lucide-react";
import { toast } from "sonner";
import { api, fmtPct, fmtUsd, ShadowReview } from "../api/client";
import { useAuth } from "../context/AuthContext";
import {
  Badge,
  Button,
  Card,
  CardBody,
  CardHeader,
  Checkbox,
  EmptyState,
  getErrorMessage,
  Input,
  PageHeader,
  PageSkeleton,
  QueryError,
  StatusBadge,
  useConfirm,
} from "../ui";

export function ShadowReviewsPage() {
  const { selectedId, activeInstallation, can } = useAuth();
  const confirm = useConfirm();
  const qc = useQueryClient();
  const [unlabeledOnly, setUnlabeledOnly] = useState(false);
  const [notes, setNotes] = useState<Record<string, string>>({});

  const reportQuery = useQuery({
    queryKey: ["shadow-report", selectedId],
    queryFn: () => api.shadowReport(selectedId!),
    enabled: !!selectedId,
  });

  const reviewsQuery = useQuery({
    queryKey: ["shadow-reviews", selectedId, unlabeledOnly],
    queryFn: () => api.listShadowReviews(selectedId!, unlabeledOnly),
    enabled: !!selectedId,
  });

  const labelMut = useMutation({
    mutationFn: ({
      reviewId,
      findingId,
      verdict,
      note,
    }: {
      reviewId: number;
      findingId: string;
      verdict: "valid" | "invalid" | "nit";
      note?: string;
    }) => api.labelFinding(selectedId!, reviewId, findingId, { verdict, note }),
    onMutate: async ({ reviewId, findingId, verdict, note }) => {
      const qKey = ["shadow-reviews", selectedId, unlabeledOnly];
      await qc.cancelQueries({ queryKey: qKey });
      const prev = qc.getQueryData<{ reviews: ShadowReview[] }>(qKey);
      if (prev) {
        qc.setQueryData<{ reviews: ShadowReview[] }>(qKey, {
          reviews: prev.reviews.map((rv) =>
            rv.review_id !== reviewId
              ? rv
              : {
                  ...rv,
                  findings: rv.findings.map((f) =>
                    f.finding_id !== findingId
                      ? f
                      : {
                          ...f,
                          label: {
                            verdict,
                            note: note ?? null,
                            labeled_by: "you",
                            labeled_at: new Date().toISOString(),
                          },
                        }
                  ),
                }
          ),
        });
      }
      return { prev, qKey };
    },
    onError: (err, _vars, ctx) => {
      if (ctx?.prev) qc.setQueryData(ctx.qKey, ctx.prev);
      toast.error(getErrorMessage(err, "Failed to save label"));
    },
    onSuccess: (_res, vars) => {
      toast.success(`Marked finding as ${vars.verdict}`);
      void qc.invalidateQueries({ queryKey: ["shadow-report", selectedId] });
      void qc.invalidateQueries({ queryKey: ["shadow-reviews", selectedId] });
    },
  });

  const promoteMut = useMutation({
    mutationFn: () => api.promoteLive(selectedId!),
    onSuccess: () => {
      toast.success("Promoted installation reviews to Live mode");
      void qc.invalidateQueries({ queryKey: ["shadow-report", selectedId] });
      void qc.invalidateQueries({ queryKey: ["overview", selectedId] });
    },
    onError: (err) => toast.error(getErrorMessage(err, "Failed to promote to live")),
  });

  const canLabel = can("labeller");
  const canAdmin = can("admin");
  const labelReason = canLabel ? null : "Requires labeller or admin role";
  const adminReason = canAdmin ? null : "Requires admin role for this installation";

  const handlePromote = async () => {
    const org = activeInstallation?.account_login ?? "confirm";
    const ok = await confirm({
      title: `Promote ${org} to Live reviews?`,
      description:
        "PR reviews will start posting inline comments and review verdicts directly on GitHub pull requests.",
      consequences: [
        "All repositories inheriting installation defaults will switch from shadow to live mode.",
        "You can revert to shadow mode anytime from Settings.",
      ],
      confirmLabel: "Promote to Live",
      tone: "warning",
      typeToConfirm: org,
    });
    if (ok) promoteMut.mutate();
  };

  if (!selectedId) {
    return (
      <EmptyState
        icon={Eye}
        title="No installation selected"
        description="Select an installation to label shadow review findings and inspect readiness."
      />
    );
  }

  if ((reportQuery.isLoading || reviewsQuery.isLoading) && !reportQuery.data && !reviewsQuery.data) {
    return <PageSkeleton />;
  }

  if (reportQuery.error && !reportQuery.data) {
    return <QueryError error={reportQuery.error} onRetry={() => void reportQuery.refetch()} />;
  }

  const report = reportQuery.data;
  const reviews = reviewsQuery.data?.reviews ?? [];

  return (
    <div className="space-y-6">
      <PageHeader
        title="Shadow Reviews & Readiness"
        description="Label shadow findings as valid, invalid, or nit to measure precision before promoting to live"
        actions={
          <div className="rounded-lg border border-border bg-surface px-3 py-1.5">
            <Checkbox
              label="Unlabeled only"
              checked={unlabeledOnly}
              onChange={setUnlabeledOnly}
            />
          </div>
        }
      />

      {report && (
        <Card className={report.ready ? "border-success/35 bg-success/5" : ""}>
          <CardHeader
            icon={report.ready ? CheckCircle2 : Sparkles}
            title={
              <span className="flex flex-wrap items-center gap-2">
                {report.ready ? "Ready for Live Mode" : "Shadow Week In Progress"}
                <StatusBadge status={report.review_mode} />
              </span>
            }
            description={
              <span className="font-mono text-xs">
                Targets: ≥ {report.targets.min_days} days · ≥ {report.targets.min_labeled} labeled ·
                precision ≥ {fmtPct(report.targets.precision)}
              </span>
            }
            actions={
              report.review_mode !== "live" ? (
                <Button
                  variant="primary"
                  icon={Rocket}
                  loading={promoteMut.isPending}
                  disabledReason={adminReason}
                  onClick={() => void handlePromote()}
                >
                  Promote to Live
                </Button>
              ) : null
            }
          />
          {report.configs.length > 0 && (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead className="border-b border-border bg-surface-2/70 text-xs text-fg-subtle">
                  <tr>
                    <th className="px-5 py-2.5 font-medium">Config</th>
                    <th className="px-3 py-2.5 font-medium">Reviews</th>
                    <th className="px-3 py-2.5 font-medium">Days</th>
                    <th className="px-3 py-2.5 font-medium">Labeled</th>
                    <th className="px-3 py-2.5 font-medium">Valid / Invalid / Nit</th>
                    <th className="px-3 py-2.5 font-medium">Precision</th>
                    <th className="px-3 py-2.5 font-medium">Cost / Review</th>
                    <th className="px-5 py-2.5 font-medium">Status</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border">
                  {report.configs.map((c) => (
                    <tr key={`${c.prompt_version}:${c.model}`}>
                      <td className="px-5 py-3 font-mono text-xs text-fg">
                        {c.model} · {c.prompt_version}
                        {c.current ? " (active)" : ""}
                      </td>
                      <td className="px-3 py-3 font-mono text-xs tabular">{c.reviews}</td>
                      <td className="px-3 py-3 font-mono text-xs tabular">{c.days}</td>
                      <td className="px-3 py-3 font-mono text-xs tabular">
                        {c.labeled}/{c.findings}
                      </td>
                      <td className="px-3 py-3 font-mono text-xs tabular">
                        {c.valid} / {c.invalid} / {c.nit}
                      </td>
                      <td className="px-3 py-3 font-mono text-xs font-semibold text-success-fg tabular">
                        {fmtPct(c.precision)}
                      </td>
                      <td className="px-3 py-3 font-mono text-xs tabular">
                        {fmtUsd(c.cost_per_review_usd, 4)}
                      </td>
                      <td className="px-5 py-3">
                        {c.ready ? (
                          <StatusBadge status="ready" />
                        ) : (
                          <span className="text-xs text-warning-fg">{c.blockers.join("; ")}</span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>
      )}

      {reviews.length === 0 ? (
        <EmptyState
          icon={Eye}
          title="No shadow reviews found"
          description="Open PRs while review mode is set to shadow to inspect and label findings here."
        />
      ) : (
        <div className="space-y-4">
          {reviews.map((rv) => (
            <Card key={rv.review_id}>
              <CardHeader
                title={`${rv.repo} #${rv.pr_number} · ${rv.title}`}
                description={
                  <span className="font-mono text-xs">
                    Review #{rv.review_id} · {rv.model} · {rv.head_sha.slice(0, 10)} ·{" "}
                    {fmtUsd(rv.cost_usd, 4)}
                  </span>
                }
                actions={<Badge mono>{rv.findings.length} findings</Badge>}
              />
              <CardBody className="space-y-3">
                {rv.findings.length === 0 ? (
                  <p className="text-sm text-fg-subtle">Clean review (0 findings).</p>
                ) : (
                  rv.findings.map((f) => {
                    const key = `${rv.review_id}:${f.finding_id}`;
                    const busy =
                      labelMut.isPending &&
                      labelMut.variables?.reviewId === rv.review_id &&
                      labelMut.variables?.findingId === f.finding_id;
                    return (
                      <div
                        key={f.finding_id}
                        className="rounded-lg border border-border bg-surface-2/50 p-4"
                      >
                        <div className="flex flex-wrap items-start justify-between gap-4">
                          <div className="min-w-0 flex-1 space-y-1.5">
                            <div className="flex flex-wrap items-center gap-2">
                              <StatusBadge status={f.severity} />
                              <Badge mono>{f.category}</Badge>
                              <span className="font-mono text-xs text-fg-muted">
                                {f.file}:{f.line_start}-{f.line_end}
                              </span>
                              {f.label && <StatusBadge status={f.label.verdict} />}
                            </div>
                            <div className="text-sm font-medium text-fg">{f.title}</div>
                            {f.body && (
                              <p className="whitespace-pre-wrap text-[13px] leading-relaxed text-fg-muted">
                                {f.body}
                              </p>
                            )}
                          </div>

                          <div className="flex shrink-0 flex-col items-end gap-2">
                            <div className="flex items-center gap-1.5">
                              {(["valid", "invalid", "nit"] as const).map((verdict) => {
                                const selected = f.label?.verdict === verdict;
                                return (
                                  <Button
                                    key={verdict}
                                    size="xs"
                                    variant={selected ? "primary" : "secondary"}
                                    aria-pressed={selected}
                                    loading={busy && labelMut.variables?.verdict === verdict}
                                    disabledReason={labelReason}
                                    onClick={() =>
                                      labelMut.mutate({
                                        reviewId: rv.review_id,
                                        findingId: f.finding_id,
                                        verdict,
                                        note: notes[key]?.trim() || undefined,
                                      })
                                    }
                                    className="capitalize"
                                  >
                                    {verdict}
                                  </Button>
                                );
                              })}
                            </div>
                            <Input
                              controlSize="sm"
                              aria-label={`Note for finding ${f.finding_id}`}
                              placeholder="Optional note…"
                              disabled={!canLabel}
                              value={notes[key] ?? f.label?.note ?? ""}
                              onChange={(e) =>
                                setNotes((prev) => ({ ...prev, [key]: e.target.value }))
                              }
                              className="w-52 text-xs"
                            />
                          </div>
                        </div>
                      </div>
                    );
                  })
                )}
              </CardBody>
            </Card>
          ))}
        </div>
      )}
    </div>
  );
}
