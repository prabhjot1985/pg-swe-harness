import React, { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowUpRight, Ban, BookOpenCheck, Download, Plus, XCircle } from "lucide-react";
import { useSearchParams } from "react-router-dom";
import { toast } from "sonner";
import { api, WikiRule } from "../api/client";
import { useAuth } from "../context/AuthContext";
import { exportCsv } from "../lib/export";
import {
  Badge,
  Button,
  Card,
  CardBody,
  CardHeader,
  Checkbox,
  EmptyState,
  Field,
  getErrorMessage,
  Input,
  PageHeader,
  Pagination,
  QueryError,
  SearchInput,
  Select,
  SkeletonCard,
  StatusBadge,
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
  useConfirm,
} from "../ui";

const PAGE_SIZE = 100;

export function WikiRulesPage() {
  const { selectedId, can } = useAuth();
  const confirm = useConfirm();
  const qc = useQueryClient();
  const [searchParams, setSearchParams] = useSearchParams();

  const tab = (searchParams.get("tab") === "candidates" ? "candidates" : "rules") as
    | "rules"
    | "candidates";
  const statusFilter = searchParams.get("status") || "active";
  const repoFilter = searchParams.get("repo_id") || "";
  const flaggedOnly = searchParams.get("flagged") === "1";
  const urlQ = searchParams.get("q") || "";
  const offset = Math.max(0, Number(searchParams.get("offset") || 0) || 0);

  const [searchInput, setSearchInput] = useState(urlQ);
  const [seedRepoId, setSeedRepoId] = useState<string>("");
  const [seedCategory, setSeedCategory] = useState("architecture");
  const [seedDesc, setSeedDesc] = useState("");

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

  const setFilterParams = (updates: Record<string, string | null>) => {
    const next = new URLSearchParams(searchParams);
    for (const [k, v] of Object.entries(updates)) {
      if (!v) next.delete(k);
      else next.set(k, v);
    }
    setSearchParams(next, { replace: true });
  };

  const overviewQuery = useQuery({
    queryKey: ["overview", selectedId, "30d"],
    queryFn: () => api.overview(selectedId!, "30d"),
    enabled: !!selectedId,
  });

  const rulesQuery = useQuery({
    queryKey: ["wiki-rules", selectedId, statusFilter, repoFilter, flaggedOnly, urlQ, offset],
    queryFn: () =>
      api.listWikiRules(selectedId!, {
        status: statusFilter,
        repo_id: repoFilter ? Number(repoFilter) : undefined,
        flagged: flaggedOnly,
        q: urlQ || undefined,
        offset,
        limit: PAGE_SIZE,
      }),
    enabled: !!selectedId,
  });

  const candidatesQuery = useQuery({
    queryKey: ["wiki-candidates", selectedId],
    queryFn: () => api.listWikiCandidates(selectedId!),
    enabled: !!selectedId,
  });

  const seedMut = useMutation({
    mutationFn: () =>
      api.seedWikiRule(selectedId!, {
        repo_id: seedRepoId ? Number(seedRepoId) : null,
        topic_category: seedCategory.trim() || "style",
        rule_description: seedDesc.trim(),
      }),
    onSuccess: () => {
      setSeedDesc("");
      toast.success("Seeded manual wiki rule");
      void qc.invalidateQueries({ queryKey: ["wiki-rules", selectedId] });
    },
    onError: (err) => toast.error(getErrorMessage(err, "Failed to seed rule")),
  });

  const patchMut = useMutation({
    mutationFn: ({ ruleId, action }: { ruleId: number; action: "deprecate" | "promote" }) =>
      api.patchWikiRule(selectedId!, ruleId, action),
    onSuccess: (_res, vars) => {
      toast.success(vars.action === "promote" ? "Promoted rule org-wide" : "Deprecated rule");
      void qc.invalidateQueries({ queryKey: ["wiki-rules", selectedId] });
      void qc.invalidateQueries({ queryKey: ["wiki-candidates", selectedId] });
    },
    onError: (err) => toast.error(getErrorMessage(err, "Failed to update rule")),
  });

  const dismissMut = useMutation({
    mutationFn: (id: number) => api.dismissWikiCandidate(selectedId!, id),
    onSuccess: () => {
      toast.success("Dismissed conflict candidate");
      void qc.invalidateQueries({ queryKey: ["wiki-candidates", selectedId] });
    },
    onError: (err) => toast.error(getErrorMessage(err, "Failed to dismiss conflict")),
  });

  const isAdmin = can("admin");
  const adminReason = isAdmin ? null : "Requires admin role for this installation";

  if (!selectedId) {
    return (
      <EmptyState
        icon={BookOpenCheck}
        title="No installation selected"
        description="Select an installation in the sidebar to inspect and govern extracted wiki conventions."
      />
    );
  }

  const repos = overviewQuery.data?.repositories ?? [];
  const rules = rulesQuery.data?.rules ?? [];
  const total = rulesQuery.data?.total ?? 0;
  const candidates = candidatesQuery.data ?? { conflicts: [], promotions: [] };
  const candidateCount = candidates.conflicts.length + candidates.promotions.length;

  const handleDeprecate = async (r: WikiRule) => {
    const ok = await confirm({
      title: `Deprecate wiki rule #${r.id}?`,
      description: r.rule_description,
      consequences: ["The rule will no longer be injected into future PR reviews or task runs."],
      confirmLabel: "Deprecate rule",
      tone: "danger",
    });
    if (ok) patchMut.mutate({ ruleId: r.id, action: "deprecate" });
  };

  const handleDismiss = async (id: number, desc: string) => {
    const ok = await confirm({
      title: "Dismiss conflict candidate?",
      description: desc,
      confirmLabel: "Dismiss",
      tone: "warning",
    });
    if (ok) dismissMut.mutate(id);
  };

  const onExport = () => {
    exportCsv("wiki-rules", rules, [
      { header: "id", value: (r) => r.id },
      { header: "scope", value: (r) => r.repo_full_name || "org-wide" },
      { header: "category", value: (r) => r.topic_category },
      { header: "status", value: (r) => r.status },
      { header: "source_type", value: (r) => r.source_type },
      { header: "confidence", value: (r) => r.confidence },
      { header: "reinforcement_count", value: (r) => r.reinforcement_count },
      { header: "injected", value: (r) => r.injected },
      { header: "rule_description", value: (r) => r.rule_description },
    ]);
    toast.success("Exported wiki rules CSV");
  };

  const onSeedSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!seedDesc.trim() || !isAdmin) return;
    seedMut.mutate();
  };

  return (
    <div className="space-y-6">
      <PageHeader
        title="Wiki Governance"
        description="Review extracted team conventions, promote repo rules org-wide, or seed manual guardrails"
        actions={
          <Button size="sm" icon={Download} onClick={onExport} disabled={!rules.length}>
            CSV
          </Button>
        }
      />

      <Tabs
        value={tab}
        onValueChange={(v) => setFilterParams({ tab: v === "rules" ? null : v })}
      >
        <TabsList aria-label="Wiki governance sections">
          <TabsTrigger value="rules" count={total}>
            Team Rules
          </TabsTrigger>
          <TabsTrigger value="candidates" count={candidateCount}>
            Conflicts & Promotions
          </TabsTrigger>
        </TabsList>

        <TabsContent value="rules" className="space-y-5">
          {/* Seed Rule Form */}
          <Card>
            <CardHeader
              title="Seed Manual Rule"
              description="Add an explicit convention that agents and reviewers must follow"
            />
            <CardBody>
              <form
                onSubmit={onSeedSubmit}
                className="grid grid-cols-1 gap-4 md:grid-cols-12 md:items-end"
              >
                <Field label="Scope" className="md:col-span-3">
                  <Select
                    value={seedRepoId}
                    onChange={(e) => setSeedRepoId(e.target.value)}
                    disabled={!isAdmin}
                  >
                    <option value="">Org-wide rule</option>
                    {repos.map((r) => (
                      <option key={r.id} value={r.id}>
                        {r.full_name}
                      </option>
                    ))}
                  </Select>
                </Field>
                <Field label="Topic category" className="md:col-span-2">
                  <Input
                    value={seedCategory}
                    onChange={(e) => setSeedCategory(e.target.value)}
                    placeholder="architecture"
                    disabled={!isAdmin}
                  />
                </Field>
                <Field
                  label="Rule description"
                  labelAside={
                    <span className="font-mono text-xs text-fg-subtle tabular">
                      {seedDesc.length}/280
                    </span>
                  }
                  className="md:col-span-5"
                >
                  <Input
                    required
                    maxLength={280}
                    value={seedDesc}
                    onChange={(e) => setSeedDesc(e.target.value)}
                    placeholder="e.g. Always pass tenant_id filter to repository queries"
                    disabled={!isAdmin}
                  />
                </Field>
                <div className="md:col-span-2">
                  <Button
                    type="submit"
                    variant="primary"
                    size="md"
                    icon={Plus}
                    loading={seedMut.isPending}
                    disabled={!seedDesc.trim()}
                    disabledReason={adminReason}
                    className="w-full"
                  >
                    Seed Rule
                  </Button>
                </div>
              </form>
            </CardBody>
          </Card>

          {/* Filters */}
          <div className="flex flex-wrap items-center gap-3">
            <SearchInput
              value={searchInput}
              onChange={setSearchInput}
              placeholder="Search rule or topic…"
            />
            <Select
              controlSize="sm"
              aria-label="Filter by rule status"
              value={statusFilter}
              onChange={(e) =>
                setFilterParams({
                  status: e.target.value === "active" ? null : e.target.value,
                  offset: null,
                })
              }
              className="w-40"
            >
              <option value="active">Active</option>
              <option value="deprecated">Deprecated</option>
              <option value="superseded">Superseded</option>
              <option value="all">All statuses</option>
            </Select>
            <Select
              controlSize="sm"
              aria-label="Filter by repository scope"
              value={repoFilter}
              onChange={(e) => setFilterParams({ repo_id: e.target.value || null, offset: null })}
              className="w-52"
            >
              <option value="">All scopes</option>
              {repos.map((r) => (
                <option key={r.id} value={r.id}>
                  {r.full_name}
                </option>
              ))}
            </Select>
            <Checkbox
              label="Flagged manual rules only"
              checked={flaggedOnly}
              onChange={(v) => setFilterParams({ flagged: v ? "1" : null, offset: null })}
            />
          </div>

          {rulesQuery.isLoading && !rulesQuery.data ? (
            <SkeletonCard rows={5} />
          ) : rulesQuery.error && !rulesQuery.data ? (
            <QueryError error={rulesQuery.error} onRetry={() => void rulesQuery.refetch()} />
          ) : rules.length === 0 ? (
            <EmptyState
              icon={BookOpenCheck}
              title="No wiki rules match"
              description="Seed a manual team rule above or merge PRs so the Wiki Agent extracts conventions automatically."
            />
          ) : (
            <div className="space-y-3">
              {rules.map((r) => (
                <Card key={r.id} className="p-4">
                  <div className="flex flex-wrap items-center justify-between gap-4">
                    <div className="min-w-0 flex-1 space-y-1.5">
                      <div className="flex flex-wrap items-center gap-2">
                        <StatusBadge status={r.status} />
                        <Badge mono>{r.repo_full_name || "org-wide"}</Badge>
                        <Badge>{r.topic_category}</Badge>
                        <span className="font-mono text-xs text-fg-subtle tabular">
                          {r.source_type} · conf {Number(r.confidence).toFixed(2)} · ×
                          {r.reinforcement_count}
                        </span>
                        {r.injected && <Badge tone="success">Injected</Badge>}
                      </div>
                      <p className="text-sm text-fg">{r.rule_description}</p>
                    </div>

                    {r.status === "active" && (
                      <div className="flex shrink-0 items-center gap-2">
                        {r.repo_id != null && (
                          <Button
                            size="sm"
                            icon={ArrowUpRight}
                            loading={
                              patchMut.isPending &&
                              patchMut.variables?.ruleId === r.id &&
                              patchMut.variables?.action === "promote"
                            }
                            disabledReason={adminReason}
                            onClick={() => patchMut.mutate({ ruleId: r.id, action: "promote" })}
                          >
                            Promote to Org
                          </Button>
                        )}
                        <Button
                          size="sm"
                          variant="danger-soft"
                          icon={Ban}
                          loading={
                            patchMut.isPending &&
                            patchMut.variables?.ruleId === r.id &&
                            patchMut.variables?.action === "deprecate"
                          }
                          disabledReason={adminReason}
                          onClick={() => void handleDeprecate(r)}
                        >
                          Deprecate
                        </Button>
                      </div>
                    )}
                  </div>
                </Card>
              ))}
            </div>
          )}

          <Card>
            <Pagination
              total={total}
              offset={offset}
              limit={PAGE_SIZE}
              count={rules.length}
              noun="rules"
              onPageChange={(nextOffset) =>
                setFilterParams({ offset: nextOffset > 0 ? String(nextOffset) : null })
              }
            />
          </Card>
        </TabsContent>

        <TabsContent value="candidates" className="space-y-6">
          <Card>
            <CardHeader
              title="Conflict Candidates"
              description="Repo rules that appear to contradict an active org-wide rule"
            />
            <CardBody className="space-y-3">
              {candidates.conflicts.length === 0 ? (
                <p className="text-sm text-fg-subtle">No open conflicts.</p>
              ) : (
                candidates.conflicts.map((c) => (
                  <div
                    key={c.id}
                    className="flex flex-wrap items-center justify-between gap-4 rounded-lg border border-border bg-surface-2/50 p-4"
                  >
                    <div className="min-w-0 flex-1 space-y-1">
                      <div className="font-mono text-xs text-fg-subtle">
                        {c.repo_full_name || `repo ${c.repo_id}`} · {c.topic_category}
                      </div>
                      <div className="text-sm font-medium text-fg">{c.rule_description}</div>
                      {c.org_rule_description && (
                        <div className="text-xs text-fg-muted">
                          Conflicts with org rule #{c.org_rule_id}: {c.org_rule_description}
                        </div>
                      )}
                    </div>
                    <Button
                      size="sm"
                      icon={XCircle}
                      loading={dismissMut.isPending && dismissMut.variables === c.id}
                      disabledReason={adminReason}
                      onClick={() => void handleDismiss(c.id, c.rule_description)}
                    >
                      Dismiss
                    </Button>
                  </div>
                ))
              )}
            </CardBody>
          </Card>

          <Card>
            <CardHeader
              title="Org Promotion Candidates"
              description="Equivalent rules learned independently across 2 or more repositories"
            />
            <CardBody className="space-y-3">
              {candidates.promotions.length === 0 ? (
                <p className="text-sm text-fg-subtle">No promotion candidates yet.</p>
              ) : (
                candidates.promotions.map((p, idx) => (
                  <div
                    key={idx}
                    className="flex flex-wrap items-center justify-between gap-4 rounded-lg border border-border bg-surface-2/50 p-4"
                  >
                    <div className="min-w-0 flex-1 space-y-1">
                      <div className="font-mono text-xs text-fg-subtle">
                        {p.topic_category} · {p.repos.length} repositories
                      </div>
                      <div className="text-sm font-medium text-fg">{p.rule_description}</div>
                    </div>
                    {p.rule_ids[0] != null && (
                      <Button
                        size="sm"
                        variant="primary"
                        icon={ArrowUpRight}
                        loading={
                          patchMut.isPending && patchMut.variables?.ruleId === p.rule_ids[0]
                        }
                        disabledReason={adminReason}
                        onClick={() =>
                          patchMut.mutate({ ruleId: p.rule_ids[0], action: "promote" })
                        }
                      >
                        Promote to Org
                      </Button>
                    )}
                  </div>
                ))
              )}
            </CardBody>
          </Card>
        </TabsContent>
      </Tabs>
    </div>
  );
}
