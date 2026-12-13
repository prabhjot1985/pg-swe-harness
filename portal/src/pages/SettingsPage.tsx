import React, { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Download,
  KeyRound,
  Lock,
  RotateCcw,
  Save,
  Settings,
  Shield,
  Sliders,
  Trash2,
  UserPlus,
  Users,
} from "lucide-react";
import { useSearchParams } from "react-router-dom";
import { toast } from "sonner";
import {
  api,
  AuditEvent,
  fmtNum,
  InstallationMember,
  ProviderSecret,
  RepoOverride,
  RepositoryInfo,
  Role,
} from "../api/client";
import { useAuth } from "../context/AuthContext";
import { exportCsv, exportJson } from "../lib/export";
import {
  Badge,
  Banner,
  Button,
  Card,
  CardBody,
  CardFooter,
  CardHeader,
  Column,
  DataTable,
  EmptyState,
  Field,
  getErrorMessage,
  Input,
  PageHeader,
  PageSkeleton,
  Pagination,
  QueryError,
  SearchInput,
  Select,
  Sheet,
  SkeletonCard,
  StatusBadge,
  StopRowClick,
  Switch,
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
  Timestamp,
  useConfirm,
} from "../ui";

type SettingsTab = "general" | "repos" | "secrets" | "members" | "audit";
const VALID_TABS = new Set<SettingsTab>(["general", "repos", "secrets", "members", "audit"]);
const AUDIT_PAGE_SIZE = 50;

export function SettingsPage() {
  const { config, selectedId, activeInstallation, can } = useAuth();
  const confirm = useConfirm();
  const qc = useQueryClient();
  const [searchParams, setSearchParams] = useSearchParams();

  const rawTab = searchParams.get("tab") as SettingsTab | null;
  const tab: SettingsTab = rawTab && VALID_TABS.has(rawTab) ? rawTab : "general";

  // General & Models form state
  const [reviewMode, setReviewMode] = useState("shadow");
  const [reviewModel, setReviewModel] = useState("");
  const [summaryModel, setSummaryModel] = useState("");
  const [agentRunner, setAgentRunner] = useState("");
  const [agentModel, setAgentModel] = useState("");
  const [maxTurns, setMaxTurns] = useState("");
  const [thinkingBudget, setThinkingBudget] = useState("");
  const [maxUsdPerRun, setMaxUsdPerRun] = useState("");
  const [ceilingUsd, setCeilingUsd] = useState("");
  const [maxIterations, setMaxIterations] = useState("");
  const [autofixSeverity, setAutofixSeverity] = useState("high");
  const [autofixCi, setAutofixCi] = useState(true);

  // Repo tab state
  const [repoQuery, setRepoQuery] = useState("");
  const [onlyEnabledRepos, setOnlyEnabledRepos] = useState(false);
  const [sheetRepo, setSheetRepo] = useState<RepositoryInfo | null>(null);
  const [repoDraft, setRepoDraft] = useState<RepoOverride>({});

  // BYOK state
  const [secretInputs, setSecretInputs] = useState<Record<string, string>>({});

  // Members state
  const [memberLogin, setMemberLogin] = useState("");
  const [memberRole, setMemberRole] = useState<Role>("viewer");

  // Audit log state
  const [auditMethod, setAuditMethod] = useState("");
  const [auditQuery, setAuditQuery] = useState("");
  const [auditOffset, setAuditOffset] = useState(0);

  const overviewQuery = useQuery({
    queryKey: ["overview", selectedId, "30d"],
    queryFn: () => api.overview(selectedId!, "30d"),
    enabled: !!selectedId,
  });

  const secretsQuery = useQuery({
    queryKey: ["secrets", selectedId],
    queryFn: () => api.listSecrets(selectedId!),
    enabled: !!selectedId && (tab === "secrets" || tab === "general"),
  });

  const membersQuery = useQuery({
    queryKey: ["members", selectedId],
    queryFn: () => api.listMembers(selectedId!),
    enabled: !!selectedId && tab === "members",
  });

  const auditQueryHook = useQuery({
    queryKey: ["audit", selectedId, auditMethod, auditQuery, auditOffset],
    queryFn: () =>
      api.listAuditEvents(selectedId!, {
        action: auditMethod || undefined,
        q: auditQuery.trim() || undefined,
        offset: auditOffset,
        limit: AUDIT_PAGE_SIZE,
      }),
    enabled: !!selectedId && tab === "audit",
  });

  const ov = overviewQuery.data;

  const syncFormFromOverview = () => {
    if (!ov) return;
    setReviewMode(ov.effective.review_mode);
    setReviewModel(ov.effective.review_model);
    setSummaryModel(ov.effective.summary_model);
    setAgentRunner(ov.effective.agent_runner);
    setAgentModel(ov.effective.agent_model);
    setMaxTurns(String(ov.effective.agent_max_turns));
    setThinkingBudget(
      ov.effective.agent_thinking_budget != null ? String(ov.effective.agent_thinking_budget) : ""
    );
    setMaxUsdPerRun(String(ov.effective.task_max_usd_per_run));
    setCeilingUsd(String(ov.effective.spend_ceiling_usd));
    setMaxIterations(String(ov.effective.task_max_iterations));
    setAutofixSeverity(ov.effective.task_autofix_min_severity);
    setAutofixCi(ov.effective.task_autofix_ci);
  };

  useEffect(() => {
    syncFormFromOverview();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ov]);

  // Validation
  const maxCeil = Number(config?.defaults.spend_max_ceiling_usd ?? 100000);
  const errors = useMemo(() => {
    const e: Record<string, string> = {};
    const turns = Number(maxTurns);
    if (maxTurns.trim() === "" || !Number.isInteger(turns) || turns < 1 || turns > 500) {
      e.maxTurns = "Integer between 1 and 500";
    }
    if (thinkingBudget.trim() !== "") {
      const tb = Number(thinkingBudget);
      if (!Number.isInteger(tb) || tb < 0 || tb > 64000) {
        e.thinkingBudget = "Integer between 0 and 64,000";
      }
    }
    const perRun = Number(maxUsdPerRun);
    if (maxUsdPerRun.trim() === "" || !Number.isFinite(perRun) || perRun < 0.1) {
      e.maxUsdPerRun = "Minimum $0.10";
    }
    const ceil = Number(ceilingUsd);
    if (ceilingUsd.trim() === "" || !Number.isFinite(ceil) || ceil < 0 || ceil > maxCeil) {
      e.ceilingUsd = `Must be $0 – $${maxCeil}`;
    }
    const iters = Number(maxIterations);
    if (
      maxIterations.trim() === "" ||
      !Number.isInteger(iters) ||
      iters < 1 ||
      iters > 5
    ) {
      e.maxIterations = "Integer between 1 and 5";
    }
    return e;
  }, [maxTurns, thinkingBudget, maxUsdPerRun, ceilingUsd, maxIterations, maxCeil]);

  const formValid = Object.keys(errors).length === 0;

  const isDirty = useMemo(() => {
    if (!ov) return false;
    const eff = ov.effective;
    return (
      reviewMode !== eff.review_mode ||
      reviewModel !== eff.review_model ||
      summaryModel !== eff.summary_model ||
      agentRunner !== eff.agent_runner ||
      agentModel !== eff.agent_model ||
      maxTurns !== String(eff.agent_max_turns) ||
      thinkingBudget !==
        (eff.agent_thinking_budget != null ? String(eff.agent_thinking_budget) : "") ||
      maxUsdPerRun !== String(eff.task_max_usd_per_run) ||
      ceilingUsd !== String(eff.spend_ceiling_usd) ||
      maxIterations !== String(eff.task_max_iterations) ||
      autofixSeverity !== eff.task_autofix_min_severity ||
      autofixCi !== eff.task_autofix_ci
    );
  }, [
    ov,
    reviewMode,
    reviewModel,
    summaryModel,
    agentRunner,
    agentModel,
    maxTurns,
    thinkingBudget,
    maxUsdPerRun,
    ceilingUsd,
    maxIterations,
    autofixSeverity,
    autofixCi,
  ]);

  const saveDefaultsMut = useMutation({
    mutationFn: () =>
      api.patchSettings(selectedId!, {
        review: { mode: reviewMode, model: reviewModel },
        summary: { model: summaryModel },
        agent: {
          runner: agentRunner,
          model: agentModel,
          max_turns: Number(maxTurns),
          thinking_budget: thinkingBudget.trim() !== "" ? Number(thinkingBudget) : null,
        },
        task: {
          max_usd_per_run: Number(maxUsdPerRun),
          max_iterations: Number(maxIterations),
          autofix_min_severity: autofixSeverity,
          autofix_ci: autofixCi,
        },
        spend: { ceiling_usd: Number(ceilingUsd) },
      }),
    onSuccess: () => {
      toast.success("Saved installation defaults");
      void qc.invalidateQueries({ queryKey: ["overview", selectedId] });
    },
    onError: (err) => toast.error(getErrorMessage(err, "Failed to save settings")),
  });

  const toggleRepoMut = useMutation({
    mutationFn: (repo: RepositoryInfo) => {
      const current = ov!.effective.task_enabled_repos;
      let next: string[];
      if (current.includes("*")) {
        next = ov!.repositories.filter((r) => r.full_name !== repo.full_name).map((r) => r.full_name);
      } else if (repo.task_enabled) {
        next = current.filter((n) => n !== repo.full_name);
      } else {
        next = [...current, repo.full_name];
      }
      return api.patchSettings(selectedId!, { task: { enabled_repos: next } });
    },
    onSuccess: (_res, repo) => {
      toast.success(`Updated task enablement for ${repo.full_name}`);
      void qc.invalidateQueries({ queryKey: ["overview", selectedId] });
    },
    onError: (err) => toast.error(getErrorMessage(err, "Failed to update repository")),
  });

  const saveRepoMut = useMutation({
    mutationFn: ({ fullName, draft }: { fullName: string; draft: RepoOverride }) =>
      api.patchSettings(selectedId!, {
        repos: {
          [fullName]: {
            review_mode: draft.review_mode || null,
            review_model: draft.review_model || null,
            summary_model: draft.summary_model || null,
            agent_runner: draft.agent_runner || null,
            agent_model: draft.agent_model || null,
            agent_max_turns: draft.agent_max_turns ? Number(draft.agent_max_turns) : null,
            thinking_budget:
              draft.thinking_budget !== undefined &&
              draft.thinking_budget !== null &&
              String(draft.thinking_budget) !== ""
                ? Number(draft.thinking_budget)
                : null,
            max_usd_per_run: draft.max_usd_per_run ? Number(draft.max_usd_per_run) : null,
          },
        },
      }),
    onSuccess: (_res, vars) => {
      setSheetRepo(null);
      toast.success(`Saved overrides for ${vars.fullName}`);
      void qc.invalidateQueries({ queryKey: ["overview", selectedId] });
    },
    onError: (err) => toast.error(getErrorMessage(err, "Failed to save repo overrides")),
  });

  const putSecretMut = useMutation({
    mutationFn: ({ provider, apiKey }: { provider: ProviderSecret["provider"]; apiKey: string }) =>
      api.putSecret(selectedId!, provider, apiKey),
    onSuccess: (_res, vars) => {
      setSecretInputs((p) => ({ ...p, [vars.provider]: "" }));
      toast.success(`Saved encrypted ${vars.provider} key`);
      void qc.invalidateQueries({ queryKey: ["secrets", selectedId] });
    },
    onError: (err) => toast.error(getErrorMessage(err, "Failed to save key")),
  });

  const deleteSecretMut = useMutation({
    mutationFn: (provider: ProviderSecret["provider"]) => api.deleteSecret(selectedId!, provider),
    onSuccess: (_res, provider) => {
      toast.success(`Removed ${provider} BYOK key`);
      void qc.invalidateQueries({ queryKey: ["secrets", selectedId] });
    },
    onError: (err) => toast.error(getErrorMessage(err, "Failed to delete key")),
  });

  const upsertMemberMut = useMutation({
    mutationFn: ({ login, role }: { login: string; role: Role }) =>
      api.upsertMember(selectedId!, login, role),
    onSuccess: (m) => {
      setMemberLogin("");
      toast.success(`Set @${m.github_login} as ${m.role}`);
      void qc.invalidateQueries({ queryKey: ["members", selectedId] });
    },
    onError: (err) => toast.error(getErrorMessage(err, "Failed to save member")),
  });

  const deleteMemberMut = useMutation({
    mutationFn: (login: string) => api.deleteMember(selectedId!, login),
    onSuccess: (_res, login) => {
      toast.success(`Removed @${login}`);
      void qc.invalidateQueries({ queryKey: ["members", selectedId] });
    },
    onError: (err) => toast.error(getErrorMessage(err, "Failed to remove member")),
  });

  const isAdmin = can("admin");
  const adminReason = isAdmin ? null : "Requires admin role for this installation";

  const onTabChange = async (nextTab: string) => {
    if (tab === "general" && isDirty) {
      const discard = await confirm({
        title: "Discard unsaved changes?",
        description: "You have unsaved changes on the General & Models tab.",
        confirmLabel: "Discard changes",
        tone: "warning",
      });
      if (!discard) return;
      syncFormFromOverview();
    }
    const next = new URLSearchParams(searchParams);
    if (nextTab === "general") next.delete("tab");
    else next.set("tab", nextTab);
    setSearchParams(next, { replace: true });
  };

  if (!selectedId) {
    return (
      <EmptyState
        icon={Settings}
        title="No installation selected"
        description="Select an installation in the sidebar to manage repository settings, keys, members, and audit logs."
      />
    );
  }

  if (overviewQuery.isLoading && !ov) {
    return <PageSkeleton />;
  }

  if (overviewQuery.error && !ov) {
    return <QueryError error={overviewQuery.error} onRetry={() => void overviewQuery.refetch()} />;
  }

  if (!ov) return null;

  const models = config?.available_models ?? [];
  const runners = config?.available_runners ?? ["gemini", "claude-code", "codex"];
  const secrets = secretsQuery.data?.secrets ?? [];
  const filteredRepos = ov.repositories.filter((r) => {
    if (onlyEnabledRepos && !r.task_enabled) return false;
    if (repoQuery.trim() && !r.full_name.toLowerCase().includes(repoQuery.trim().toLowerCase())) {
      return false;
    }
    return true;
  });

  const handleSaveDefaults = (e: React.FormEvent) => {
    e.preventDefault();
    if (!formValid || !isAdmin) return;
    saveDefaultsMut.mutate();
  };

  const handleRemoveSecret = async (provider: ProviderSecret["provider"]) => {
    const ok = await confirm({
      title: `Remove ${provider} BYOK key?`,
      description: `Runs and reviews for ${ov.installation.account_login} will fall back to the host key if configured.`,
      confirmLabel: "Remove key",
      tone: "danger",
      typeToConfirm: provider,
    });
    if (ok) deleteSecretMut.mutate(provider);
  };

  const handleRemoveMember = async (m: InstallationMember) => {
    const ok = await confirm({
      title: `Remove @${m.github_login}?`,
      description: "This user will lose explicit portal access unless they are a GitHub org admin.",
      confirmLabel: "Remove member",
      tone: "danger",
    });
    if (ok) deleteMemberMut.mutate(m.github_login);
  };

  const repoColumns: Column<RepositoryInfo>[] = [
    {
      id: "repo",
      header: "Repository",
      sortValue: (r) => r.full_name,
      cell: (r) => (
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-mono font-medium text-fg">{r.full_name}</span>
            {Object.keys(r.overrides || {}).length > 0 && <Badge tone="info">Overrides</Badge>}
          </div>
          <div className="mt-0.5 text-xs text-fg-subtle">
            Branch: <code className="font-mono">{r.default_branch}</code> · {fmtNum(r.indexed_files)}{" "}
            files indexed
          </div>
        </div>
      ),
    },
    {
      id: "index",
      header: "Code Index",
      sortValue: (r) => r.embedding_status,
      cell: (r) => <StatusBadge status={r.embedding_status} />,
    },
    {
      id: "tasks",
      header: "Tasks Enabled",
      cell: (r) => (
        <StopRowClick>
          <Switch
            aria-label={`Toggle tasks for ${r.full_name}`}
            checked={r.task_enabled}
            disabled={!isAdmin || toggleRepoMut.isPending}
            onCheckedChange={() => toggleRepoMut.mutate(r)}
          />
        </StopRowClick>
      ),
    },
    {
      id: "action",
      header: "Overrides",
      align: "right",
      cell: (r) => (
        <Button
          size="xs"
          icon={Sliders}
          onClick={() => {
            setSheetRepo(r);
            setRepoDraft({ ...r.overrides });
          }}
        >
          Configure
        </Button>
      ),
    },
  ];

  const auditRows = auditQueryHook.data?.events ?? [];
  const auditTotal = auditQueryHook.data?.total ?? 0;

  const auditColumns: Column<AuditEvent>[] = [
    {
      id: "time",
      header: "Time",
      cell: (ev) => <Timestamp iso={ev.created_at} className="text-fg-muted" />,
    },
    {
      id: "actor",
      header: "Actor",
      cell: (ev) => <span className="font-mono text-xs font-medium text-fg">{ev.actor}</span>,
    },
    {
      id: "method",
      header: "Method",
      cell: (ev) => (
        <Badge tone={ev.method === "DELETE" ? "danger" : "neutral"} mono>
          {ev.method}
        </Badge>
      ),
    },
    {
      id: "path",
      header: "Endpoint",
      cell: (ev) => <span className="font-mono text-xs text-fg-muted">{ev.path}</span>,
    },
    {
      id: "req",
      header: "Request ID",
      hideBelow: "lg",
      cell: (ev) => (
        <span className="font-mono text-xs text-fg-subtle">
          {ev.request_id ? ev.request_id.slice(0, 12) : "—"}
        </span>
      ),
    },
  ];

  const onExportAudit = (format: "csv" | "json") => {
    if (format === "json") {
      exportJson(`${ov.installation.account_login}-audit-log`, auditRows);
    } else {
      exportCsv(`${ov.installation.account_login}-audit-log`, auditRows, [
        { header: "id", value: (e) => e.id },
        { header: "created_at", value: (e) => e.created_at },
        { header: "actor", value: (e) => e.actor },
        { header: "method", value: (e) => e.method },
        { header: "path", value: (e) => e.path },
        { header: "request_id", value: (e) => e.request_id },
      ]);
    }
    toast.success(`Exported audit log (${format.toUpperCase()})`);
  };

  return (
    <div className="space-y-6">
      <PageHeader
        title="Settings"
        description={`Configuration, repository overrides, BYOK secrets, access control, and audit log for ${activeInstallation?.account_login ?? ov.installation.account_login}`}
      />

      {!isAdmin && (
        <Banner tone="info" title="Read-only access">
          You have view-only permissions for this installation. Ask an admin to update settings or
          secrets.
        </Banner>
      )}

      <Tabs value={tab} onValueChange={(v) => void onTabChange(v)}>
        <TabsList aria-label="Settings sections">
          <TabsTrigger value="general" icon={Sliders}>
            General & Models
          </TabsTrigger>
          <TabsTrigger value="repos" count={ov.repositories.length}>
            Repositories
          </TabsTrigger>
          <TabsTrigger value="secrets" icon={KeyRound}>
            API Keys (BYOK)
          </TabsTrigger>
          <TabsTrigger value="members" icon={Users}>
            Members & Roles
          </TabsTrigger>
          <TabsTrigger value="audit" icon={Shield}>
            Audit Log
          </TabsTrigger>
        </TabsList>

        {/* General & Models */}
        <TabsContent value="general">
          <form onSubmit={handleSaveDefaults}>
            <Card>
              <CardHeader
                title="Installation Defaults & Spend Ceilings"
                description="Applied to all repositories unless overridden in the Repositories tab"
              />
              <CardBody className="grid grid-cols-1 gap-5 sm:grid-cols-2 lg:grid-cols-3">
                <Field label="Review Mode" hint="Shadow records findings without posting PR comments">
                  <Select
                    value={reviewMode}
                    disabled={!isAdmin}
                    onChange={(e) => setReviewMode(e.target.value)}
                  >
                    <option value="shadow">shadow (record only)</option>
                    <option value="live">live (post to GitHub)</option>
                  </Select>
                </Field>
                <Field label="Review Model">
                  <Select
                    value={reviewModel}
                    disabled={!isAdmin}
                    onChange={(e) => setReviewModel(e.target.value)}
                  >
                    {models.map((m) => (
                      <option key={m} value={m}>
                        {m}
                      </option>
                    ))}
                  </Select>
                </Field>
                <Field label="Summary / Wiki Model">
                  <Select
                    value={summaryModel}
                    disabled={!isAdmin}
                    onChange={(e) => setSummaryModel(e.target.value)}
                  >
                    {models.map((m) => (
                      <option key={m} value={m}>
                        {m}
                      </option>
                    ))}
                  </Select>
                </Field>
                <Field label="Coding Runner">
                  <Select
                    value={agentRunner}
                    disabled={!isAdmin}
                    onChange={(e) => setAgentRunner(e.target.value)}
                  >
                    {runners.map((r) => (
                      <option key={r} value={r}>
                        {r}
                      </option>
                    ))}
                  </Select>
                </Field>
                <Field label="Coding Model">
                  <Select
                    value={agentModel}
                    disabled={!isAdmin}
                    onChange={(e) => setAgentModel(e.target.value)}
                  >
                    {models.map((m) => (
                      <option key={m} value={m}>
                        {m}
                      </option>
                    ))}
                  </Select>
                </Field>
                <Field label="Max Turns" error={errors.maxTurns}>
                  <Input
                    type="number"
                    min={1}
                    max={500}
                    disabled={!isAdmin}
                    value={maxTurns}
                    onChange={(e) => setMaxTurns(e.target.value)}
                    className="font-mono"
                  />
                </Field>
                <Field
                  label="Thinking Token Cap"
                  hint="Leave blank for unbounded"
                  error={errors.thinkingBudget}
                >
                  <Input
                    type="number"
                    min={0}
                    max={64000}
                    placeholder="Optional cap"
                    disabled={!isAdmin}
                    value={thinkingBudget}
                    onChange={(e) => setThinkingBudget(e.target.value)}
                    className="font-mono"
                  />
                </Field>
                <Field label="Max USD / Run" error={errors.maxUsdPerRun}>
                  <Input
                    type="number"
                    step="0.25"
                    min={0.1}
                    disabled={!isAdmin}
                    value={maxUsdPerRun}
                    onChange={(e) => setMaxUsdPerRun(e.target.value)}
                    className="font-mono"
                  />
                </Field>
                <Field
                  label="Monthly Spend Ceiling (USD)"
                  hint={`Deployment max: $${maxCeil}`}
                  error={errors.ceilingUsd}
                >
                  <Input
                    type="number"
                    step="1"
                    min={0}
                    max={maxCeil}
                    disabled={!isAdmin}
                    value={ceilingUsd}
                    onChange={(e) => setCeilingUsd(e.target.value)}
                    className="font-mono"
                  />
                </Field>
                <Field label="Max Iterations" error={errors.maxIterations}>
                  <Input
                    type="number"
                    min={1}
                    max={5}
                    disabled={!isAdmin}
                    value={maxIterations}
                    onChange={(e) => setMaxIterations(e.target.value)}
                    className="font-mono"
                  />
                </Field>
                <Field label="Autofix Min Severity">
                  <Select
                    value={autofixSeverity}
                    disabled={!isAdmin}
                    onChange={(e) => setAutofixSeverity(e.target.value)}
                  >
                    <option value="low">low</option>
                    <option value="medium">medium</option>
                    <option value="high">high</option>
                    <option value="critical">critical</option>
                  </Select>
                </Field>
                <div className="flex items-center pt-5">
                  <Switch
                    label="Auto-iterate on CI failure"
                    checked={autofixCi}
                    disabled={!isAdmin}
                    onCheckedChange={setAutofixCi}
                  />
                </div>
              </CardBody>
              <CardFooter className="justify-between">
                <span className="text-xs text-fg-subtle">
                  {isDirty ? "You have unsaved changes." : "All changes saved."}
                </span>
                <div className="flex items-center gap-2">
                  {isDirty && (
                    <Button icon={RotateCcw} onClick={syncFormFromOverview}>
                      Reset
                    </Button>
                  )}
                  <Button
                    type="submit"
                    variant="primary"
                    icon={Save}
                    loading={saveDefaultsMut.isPending}
                    disabled={!isDirty || !formValid}
                    disabledReason={adminReason}
                  >
                    Save Defaults
                  </Button>
                </div>
              </CardFooter>
            </Card>
          </form>
        </TabsContent>

        {/* Repositories */}
        <TabsContent value="repos">
          <Card>
            <CardHeader
              title={`Repositories & Per-Repo Overrides (${filteredRepos.length})`}
              description="Toggle Task Orchestrator execution and configure repository-specific model tiering"
              actions={
                <>
                  <SearchInput
                    value={repoQuery}
                    onChange={setRepoQuery}
                    placeholder="Filter repositories…"
                  />
                  <Button
                    size="sm"
                    variant={onlyEnabledRepos ? "primary" : "secondary"}
                    onClick={() => setOnlyEnabledRepos((v) => !v)}
                  >
                    {onlyEnabledRepos ? "Tasks enabled only" : "All repos"}
                  </Button>
                </>
              }
            />
            <DataTable
              caption="Installation repositories"
              rows={filteredRepos}
              columns={repoColumns}
              rowKey={(r) => r.id}
              empty={
                <EmptyState
                  compact
                  title="No repositories match"
                  description="Clear your search filter or install the app on additional repositories."
                />
              }
            />
          </Card>

          <Sheet
            open={!!sheetRepo}
            onOpenChange={(v) => !v && setSheetRepo(null)}
            title={sheetRepo?.full_name ?? "Repository overrides"}
            description="Blank fields inherit the installation default shown below."
            footer={
              <>
                <Button
                  icon={RotateCcw}
                  disabledReason={adminReason}
                  onClick={() => setRepoDraft({})}
                >
                  Clear overrides
                </Button>
                <Button variant="secondary" onClick={() => setSheetRepo(null)}>
                  Cancel
                </Button>
                <Button
                  variant="primary"
                  icon={Save}
                  loading={saveRepoMut.isPending}
                  disabledReason={adminReason}
                  onClick={() =>
                    sheetRepo &&
                    saveRepoMut.mutate({ fullName: sheetRepo.full_name, draft: repoDraft })
                  }
                >
                  Save Repo
                </Button>
              </>
            }
          >
            <div className="space-y-4">
              <Field label="Review mode" hint={`Inherits: ${ov.effective.review_mode}`}>
                <Select
                  disabled={!isAdmin}
                  value={repoDraft.review_mode ?? ""}
                  onChange={(e) =>
                    setRepoDraft((d) => ({
                      ...d,
                      review_mode: (e.target.value || null) as RepoOverride["review_mode"],
                    }))
                  }
                >
                  <option value="">Inherit ({ov.effective.review_mode})</option>
                  <option value="shadow">shadow</option>
                  <option value="live">live</option>
                </Select>
              </Field>
              <Field label="Review model" hint={`Inherits: ${ov.effective.review_model}`}>
                <Select
                  disabled={!isAdmin}
                  value={repoDraft.review_model ?? ""}
                  onChange={(e) =>
                    setRepoDraft((d) => ({ ...d, review_model: e.target.value || null }))
                  }
                >
                  <option value="">Inherit ({ov.effective.review_model})</option>
                  {models.map((m) => (
                    <option key={m} value={m}>
                      {m}
                    </option>
                  ))}
                </Select>
              </Field>
              <Field label="Summary model" hint={`Inherits: ${ov.effective.summary_model}`}>
                <Select
                  disabled={!isAdmin}
                  value={repoDraft.summary_model ?? ""}
                  onChange={(e) =>
                    setRepoDraft((d) => ({ ...d, summary_model: e.target.value || null }))
                  }
                >
                  <option value="">Inherit ({ov.effective.summary_model})</option>
                  {models.map((m) => (
                    <option key={m} value={m}>
                      {m}
                    </option>
                  ))}
                </Select>
              </Field>
              <Field label="Coding runner" hint={`Inherits: ${ov.effective.agent_runner}`}>
                <Select
                  disabled={!isAdmin}
                  value={repoDraft.agent_runner ?? ""}
                  onChange={(e) =>
                    setRepoDraft((d) => ({ ...d, agent_runner: e.target.value || null }))
                  }
                >
                  <option value="">Inherit ({ov.effective.agent_runner})</option>
                  {runners.map((r) => (
                    <option key={r} value={r}>
                      {r}
                    </option>
                  ))}
                </Select>
              </Field>
              <Field label="Coding model" hint={`Inherits: ${ov.effective.agent_model}`}>
                <Select
                  disabled={!isAdmin}
                  value={repoDraft.agent_model ?? ""}
                  onChange={(e) =>
                    setRepoDraft((d) => ({ ...d, agent_model: e.target.value || null }))
                  }
                >
                  <option value="">Inherit ({ov.effective.agent_model})</option>
                  {models.map((m) => (
                    <option key={m} value={m}>
                      {m}
                    </option>
                  ))}
                </Select>
              </Field>
              <Field label="Max turns" hint={`Inherits: ${ov.effective.agent_max_turns}`}>
                <Input
                  type="number"
                  min={1}
                  max={500}
                  disabled={!isAdmin}
                  placeholder={`inherits: ${ov.effective.agent_max_turns}`}
                  value={repoDraft.agent_max_turns ?? ""}
                  onChange={(e) =>
                    setRepoDraft((d) => ({
                      ...d,
                      agent_max_turns: e.target.value ? Number(e.target.value) : null,
                    }))
                  }
                  className="font-mono"
                />
              </Field>
              <Field
                label="Thinking budget"
                hint={`Inherits: ${ov.effective.agent_thinking_budget ?? "unbounded"}`}
              >
                <Input
                  type="number"
                  min={0}
                  max={64000}
                  disabled={!isAdmin}
                  placeholder={`inherits: ${ov.effective.agent_thinking_budget ?? "unbounded"}`}
                  value={repoDraft.thinking_budget ?? ""}
                  onChange={(e) =>
                    setRepoDraft((d) => ({
                      ...d,
                      thinking_budget: e.target.value !== "" ? Number(e.target.value) : null,
                    }))
                  }
                  className="font-mono"
                />
              </Field>
              <Field
                label="Max USD / run"
                hint={`Inherits: $${ov.effective.task_max_usd_per_run}`}
              >
                <Input
                  type="number"
                  step="0.25"
                  min={0.1}
                  disabled={!isAdmin}
                  placeholder={`inherits: ${ov.effective.task_max_usd_per_run}`}
                  value={repoDraft.max_usd_per_run ?? ""}
                  onChange={(e) =>
                    setRepoDraft((d) => ({
                      ...d,
                      max_usd_per_run: e.target.value || null,
                    }))
                  }
                  className="font-mono"
                />
              </Field>
            </div>
          </Sheet>
        </TabsContent>

        {/* BYOK Keys */}
        <TabsContent value="secrets">
          <Card>
            <CardHeader
              title="BYOK Provider API Keys"
              description="Keys are encrypted at rest with AES-256-GCM and injected only inside the LLM gateway. Plaintext keys are never returned."
            />
            <CardBody>
              {secretsQuery.isLoading && !secretsQuery.data ? (
                <SkeletonCard rows={3} />
              ) : (
                <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
                  {secrets.map((s) => (
                    <div
                      key={s.provider}
                      className="flex flex-col justify-between rounded-xl border border-border bg-surface-2/50 p-4"
                    >
                      <div>
                        <div className="flex items-center justify-between">
                          <span className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-fg">
                            <KeyRound className="h-3.5 w-3.5 text-fg-subtle" aria-hidden />
                            {s.provider}
                          </span>
                          <StatusBadge status={s.configured ? "configured" : "not_configured"} />
                        </div>
                        <p className="mt-2 font-mono text-xs text-fg-muted">
                          {s.configured
                            ? `Stored (${s.hint}) · by ${s.updated_by}`
                            : "Using deployment default key"}
                        </p>
                      </div>
                      <div className="mt-4 flex gap-2">
                        <Input
                          controlSize="sm"
                          type="password"
                          aria-label={`${s.provider} API key`}
                          disabled={!isAdmin}
                          value={secretInputs[s.provider] || ""}
                          onChange={(e) =>
                            setSecretInputs((p) => ({ ...p, [s.provider]: e.target.value }))
                          }
                          placeholder={s.configured ? "Rotate key…" : "Paste API key…"}
                          className="font-mono"
                        />
                        <Button
                          size="sm"
                          loading={
                            putSecretMut.isPending && putSecretMut.variables?.provider === s.provider
                          }
                          disabled={!(secretInputs[s.provider] || "").trim()}
                          disabledReason={adminReason}
                          onClick={() =>
                            putSecretMut.mutate({
                              provider: s.provider,
                              apiKey: (secretInputs[s.provider] || "").trim(),
                            })
                          }
                        >
                          Save
                        </Button>
                        {s.configured && (
                          <Button
                            size="sm"
                            variant="danger-soft"
                            iconOnly
                            icon={Trash2}
                            aria-label={`Remove ${s.provider} key`}
                            disabledReason={adminReason}
                            onClick={() => void handleRemoveSecret(s.provider)}
                          />
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </CardBody>
          </Card>
        </TabsContent>

        {/* Members & Roles */}
        <TabsContent value="members" className="space-y-5">
          <Card>
            <CardHeader
              title="Team Members & RBAC Roles"
              description="GitHub org admins automatically receive Admin access. Grant Viewer or Labeller access to other team members."
            />
            <CardBody className="space-y-5">
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  if (!memberLogin.trim() || !isAdmin) return;
                  upsertMemberMut.mutate({ login: memberLogin.trim(), role: memberRole });
                }}
                className="grid grid-cols-1 gap-3 sm:grid-cols-12 sm:items-end"
              >
                <Field label="GitHub username" className="sm:col-span-5">
                  <Input
                    value={memberLogin}
                    onChange={(e) => setMemberLogin(e.target.value)}
                    placeholder="octocat"
                    disabled={!isAdmin}
                  />
                </Field>
                <Field label="Role" className="sm:col-span-4">
                  <Select
                    value={memberRole}
                    disabled={!isAdmin}
                    onChange={(e) => setMemberRole(e.target.value as Role)}
                  >
                    <option value="viewer">Viewer (read-only)</option>
                    <option value="labeller">Labeller (read + label shadow reviews)</option>
                    <option value="admin">Admin (full control)</option>
                  </Select>
                </Field>
                <div className="sm:col-span-3">
                  <Button
                    type="submit"
                    variant="primary"
                    size="md"
                    icon={UserPlus}
                    loading={upsertMemberMut.isPending}
                    disabled={!memberLogin.trim()}
                    disabledReason={adminReason}
                    className="w-full"
                  >
                    Add / Update
                  </Button>
                </div>
              </form>

              <DataTable
                caption="Explicit installation members"
                rows={membersQuery.data?.members}
                loading={membersQuery.isLoading}
                error={membersQuery.error}
                onRetry={() => void membersQuery.refetch()}
                rowKey={(m) => m.github_login}
                columns={[
                  {
                    id: "login",
                    header: "GitHub User",
                    cell: (m) => <span className="font-mono font-medium text-fg">@{m.github_login}</span>,
                  },
                  {
                    id: "role",
                    header: "Role",
                    cell: (m) => (
                      <Badge
                        tone={m.role === "admin" ? "info" : m.role === "labeller" ? "success" : "neutral"}
                      >
                        {m.role}
                      </Badge>
                    ),
                  },
                  {
                    id: "addedBy",
                    header: "Granted By",
                    hideBelow: "md",
                    cell: (m) => <span className="font-mono text-xs text-fg-muted">{m.added_by}</span>,
                  },
                  {
                    id: "updated",
                    header: "Updated",
                    hideBelow: "sm",
                    cell: (m) => <Timestamp iso={m.updated_at} className="text-fg-muted" />,
                  },
                  {
                    id: "action",
                    header: "Action",
                    align: "right",
                    cell: (m) => (
                      <Button
                        size="xs"
                        variant="danger-soft"
                        icon={Trash2}
                        disabledReason={adminReason}
                        onClick={() => void handleRemoveMember(m)}
                      >
                        Remove
                      </Button>
                    ),
                  },
                ]}
                empty={
                  <EmptyState
                    compact
                    icon={Users}
                    title="No explicit members added"
                    description="Only GitHub organization owners/admins currently have access."
                  />
                }
              />
            </CardBody>
          </Card>

          <Card>
            <CardHeader
              icon={Lock}
              title="Enterprise SSO (SAML 2.0 / OIDC)"
              description="Identity provider integration for Okta, Microsoft Entra ID, and Google Workspace"
              actions={<Badge tone="neutral">Roadmap</Badge>}
            />
            <CardBody className="text-sm text-fg-muted">
              GitHub OAuth + installation RBAC is active today. SAML/OIDC group-to-role mapping is
              planned for multi-org enterprise deployments.
            </CardBody>
          </Card>
        </TabsContent>

        {/* Audit Log */}
        <TabsContent value="audit">
          <Card>
            <CardHeader
              title={`Audit Log (${fmtNum(auditTotal)})`}
              description="Every state-changing portal action recorded with actor, HTTP method, endpoint, and request ID"
              actions={
                <>
                  <SearchInput
                    value={auditQuery}
                    onChange={(v) => {
                      setAuditQuery(v);
                      setAuditOffset(0);
                    }}
                    placeholder="Filter actor or path…"
                  />
                  <Select
                    controlSize="sm"
                    aria-label="Filter by HTTP method"
                    value={auditMethod}
                    onChange={(e) => {
                      setAuditMethod(e.target.value);
                      setAuditOffset(0);
                    }}
                    className="w-32"
                  >
                    <option value="">All methods</option>
                    <option value="POST">POST</option>
                    <option value="PUT">PUT</option>
                    <option value="PATCH">PATCH</option>
                    <option value="DELETE">DELETE</option>
                  </Select>
                  <Button
                    size="sm"
                    icon={Download}
                    disabled={!auditRows.length}
                    onClick={() => onExportAudit("csv")}
                  >
                    CSV
                  </Button>
                  <Button
                    size="sm"
                    icon={Download}
                    disabled={!auditRows.length}
                    onClick={() => onExportAudit("json")}
                  >
                    JSON
                  </Button>
                </>
              }
            />
            <DataTable
              caption="Portal audit events"
              rows={auditQueryHook.data ? auditRows : undefined}
              loading={auditQueryHook.isLoading}
              error={auditQueryHook.error}
              onRetry={() => void auditQueryHook.refetch()}
              columns={auditColumns}
              rowKey={(e) => e.id}
              empty={
                <EmptyState
                  compact
                  icon={Shield}
                  title="No audit events yet"
                  description="Settings updates, member changes, and task controls appear here automatically."
                />
              }
            />
            <Pagination
              total={auditTotal}
              offset={auditOffset}
              limit={AUDIT_PAGE_SIZE}
              count={auditRows.length}
              noun="events"
              onPageChange={setAuditOffset}
            />
          </Card>
        </TabsContent>
      </Tabs>
    </div>
  );
}
