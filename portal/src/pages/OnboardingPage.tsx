import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeft,
  ArrowRight,
  Check,
  CheckCircle2,
  ExternalLink,
  GitBranch,
  RefreshCw,
  Rocket,
  Settings,
  Sliders,
} from "lucide-react";
import { Link, useSearchParams } from "react-router-dom";
import { toast } from "sonner";
import { api, RepositoryInfo } from "../api/client";
import { useAuth } from "../context/AuthContext";
import {
  Badge,
  Banner,
  Button,
  Card,
  CardBody,
  CardFooter,
  CardHeader,
  EmptyState,
  Field,
  getErrorMessage,
  Input,
  LinkButton,
  PageHeader,
  PageSkeleton,
  QueryError,
  SearchInput,
  Select,
  StatusBadge,
  Switch,
} from "../ui";

const STEPS = [
  { id: 1, title: "Connect GitHub", icon: GitBranch },
  { id: 2, title: "Select Repositories", icon: CheckCircle2 },
  { id: 3, title: "Models & Spend Cap", icon: Sliders },
] as const;

export function OnboardingPage() {
  const { me, config, selectedId, refreshInstallations, can } = useAuth();
  const qc = useQueryClient();
  const [searchParams] = useSearchParams();
  const [step, setStep] = useState<number>(() => (selectedId ? 2 : 1));
  const [repoQuery, setRepoQuery] = useState("");

  const [reviewMode, setReviewMode] = useState("shadow");
  const [reviewModel, setReviewModel] = useState("");
  const [agentRunner, setAgentRunner] = useState("");
  const [agentModel, setAgentModel] = useState("");
  const [ceilingUsd, setCeilingUsd] = useState("");
  const [maxUsdPerRun, setMaxUsdPerRun] = useState("");
  const [done, setDone] = useState(false);

  const installedParam = searchParams.get("installation_id");
  const setupAction = searchParams.get("setup_action");

  const overviewQuery = useQuery({
    queryKey: ["overview", selectedId, "30d"],
    queryFn: () => api.overview(selectedId!, "30d"),
    enabled: !!selectedId,
  });

  useEffect(() => {
    const ov = overviewQuery.data;
    if (!ov) return;
    setReviewMode(ov.effective.review_mode);
    setReviewModel(ov.effective.review_model);
    setAgentRunner(ov.effective.agent_runner);
    setAgentModel(ov.effective.agent_model);
    setCeilingUsd(String(ov.effective.spend_ceiling_usd));
    setMaxUsdPerRun(String(ov.effective.task_max_usd_per_run));
  }, [overviewQuery.data]);

  const toggleRepoMut = useMutation({
    mutationFn: (repo: RepositoryInfo) => {
      const ov = overviewQuery.data!;
      const current = ov.effective.task_enabled_repos;
      let next: string[];
      if (current.includes("*")) {
        next = ov.repositories.filter((r) => r.full_name !== repo.full_name).map((r) => r.full_name);
      } else if (repo.task_enabled) {
        next = current.filter((n) => n !== repo.full_name);
      } else {
        next = [...current, repo.full_name];
      }
      return api.patchSettings(selectedId!, { task: { enabled_repos: next } });
    },
    onSuccess: (_res, repo) => {
      toast.success(
        `${repo.task_enabled ? "Disabled" : "Enabled"} Task Orchestrator for ${repo.full_name}`
      );
      void qc.invalidateQueries({ queryKey: ["overview", selectedId] });
    },
    onError: (err) => toast.error(getErrorMessage(err, "Failed to update repository")),
  });

  const saveBudgetMut = useMutation({
    mutationFn: () =>
      api.patchSettings(selectedId!, {
        review: { mode: reviewMode, model: reviewModel },
        agent: { runner: agentRunner, model: agentModel },
        task: { max_usd_per_run: Number(maxUsdPerRun) },
        spend: { ceiling_usd: Number(ceilingUsd) },
      }),
    onSuccess: () => {
      toast.success("Setup saved");
      setDone(true);
      void qc.invalidateQueries({ queryKey: ["overview", selectedId] });
    },
    onError: (err) => toast.error(getErrorMessage(err, "Failed to save configuration")),
  });

  const maxCeil = Number(config?.defaults.spend_max_ceiling_usd ?? 100000);
  const ceilNum = Number(ceilingUsd);
  const perRunNum = Number(maxUsdPerRun);
  const ceilErr =
    ceilingUsd.trim() === "" || Number.isNaN(ceilNum) || ceilNum < 0 || ceilNum > maxCeil
      ? `Enter a value between $0 and $${maxCeil}`
      : null;
  const perRunErr =
    maxUsdPerRun.trim() === "" || Number.isNaN(perRunNum) || perRunNum < 0.1
      ? "Enter at least $0.10 per run"
      : null;

  const isAdmin = can("admin");
  const adminReason = isAdmin ? null : "Requires admin role for this installation";
  const models = config?.available_models ?? [];
  const runners = config?.available_runners ?? ["gemini", "claude-code", "codex"];
  const ov = overviewQuery.data;

  const filteredRepos = (ov?.repositories ?? []).filter(
    (r) => !repoQuery.trim() || r.full_name.toLowerCase().includes(repoQuery.trim().toLowerCase())
  );
  const enabledCount = (ov?.repositories ?? []).filter((r) => r.task_enabled).length;

  return (
    <div className="space-y-6">
      <PageHeader
        title="Setup Wizard"
        description="Onboard a GitHub organization, enable repositories for coding tasks, and set spend guardrails"
        actions={
          <LinkButton to="/settings" variant="secondary" icon={Settings}>
            Full Settings
          </LinkButton>
        }
      />

      {installedParam && (
        <Banner tone="success" title="GitHub App installed">
          Installation <code className="font-mono">#{installedParam}</code> ({setupAction || "install"})
          detected. Choose which repositories to enable below.
        </Banner>
      )}

      {/* Stepper */}
      <nav aria-label="Setup steps" className="grid grid-cols-1 gap-3 sm:grid-cols-3">
        {STEPS.map((s) => {
          const Icon = s.icon;
          const active = step === s.id && !done;
          const completed = done || step > s.id || (s.id === 1 && !!selectedId);
          return (
            <button
              key={s.id}
              type="button"
              onClick={() => {
                setDone(false);
                setStep(s.id);
              }}
              className={`flex items-center gap-3 rounded-xl border px-4 py-3 text-left transition-colors ${
                active
                  ? "border-accent bg-accent/10 text-fg"
                  : completed
                    ? "border-success/35 bg-surface text-fg"
                    : "border-border bg-surface text-fg-muted hover:border-border-strong"
              }`}
            >
              <span
                className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-lg ${
                  completed && !active
                    ? "bg-success/15 text-success-fg"
                    : active
                      ? "bg-accent text-on-accent"
                      : "bg-surface-2 text-fg-subtle"
                }`}
              >
                {completed && !active ? <Check className="h-4 w-4" /> : <Icon className="h-4 w-4" />}
              </span>
              <div>
                <div className="text-xs text-fg-subtle">Step {s.id}</div>
                <div className="text-sm font-medium">{s.title}</div>
              </div>
            </button>
          );
        })}
      </nav>

      {done ? (
        <Card>
          <CardBody className="flex flex-col items-center py-12 text-center">
            <div className="mb-4 flex h-12 w-12 items-center justify-center rounded-full bg-success/15 text-success-fg">
              <Rocket className="h-6 w-6" />
            </div>
            <h2 className="text-lg font-semibold text-fg">
              {ov?.installation.account_login ?? "Your installation"} is ready
            </h2>
            <p className="mt-1.5 max-w-md text-sm text-fg-muted">
              {enabledCount} repository(ies) enabled for tasks, review mode set to{" "}
              <code className="font-mono">{reviewMode}</code>, and monthly spend capped at $
              {ceilingUsd}.
            </p>
            <div className="mt-6 flex flex-wrap justify-center gap-3">
              <LinkButton to="/" variant="primary">
                Go to Dashboard
              </LinkButton>
              <LinkButton to="/settings?tab=secrets" variant="secondary">
                Configure BYOK API Keys
              </LinkButton>
              <LinkButton to="/settings?tab=members" variant="secondary">
                Invite Team Members
              </LinkButton>
            </div>
          </CardBody>
        </Card>
      ) : step === 1 ? (
        <Card>
          <CardHeader
            title="Step 1 · Connect your GitHub Organization"
            description="Install the GitHub App on the organizations or repositories you want the harness to review and work on"
          />
          <CardBody className="space-y-4">
            {selectedId && ov ? (
              <Banner tone="info" title={`Connected to ${ov.installation.account_login}`}>
                {ov.repositories.length} repository(ies) synced. You can install on additional
                organizations or continue to repository selection.
              </Banner>
            ) : (
              <EmptyState
                compact
                icon={GitBranch}
                title="No GitHub App installation found"
                description="Install the GitHub App and wait a moment for the installation webhook, then click Sync."
              />
            )}

            <div className="flex flex-wrap items-center gap-3">
              {me?.install_url && (
                <LinkButton href={me.install_url} external variant="primary" iconRight={ExternalLink}>
                  Install GitHub App
                </LinkButton>
              )}
              {me?.user?.auth_kind === "github" && (
                <Button
                  icon={RefreshCw}
                  onClick={() =>
                    void refreshInstallations().then(() => toast.success("Installations synced"))
                  }
                >
                  Sync Installations
                </Button>
              )}
            </div>
          </CardBody>
          <CardFooter>
            <Button
              variant="primary"
              iconRight={ArrowRight}
              disabled={!selectedId}
              onClick={() => setStep(2)}
            >
              Continue to Repositories
            </Button>
          </CardFooter>
        </Card>
      ) : !selectedId ? (
        <EmptyState
          title="Connect an installation first"
          description="Complete Step 1 to select repositories and model defaults."
          action={
            <Button variant="primary" onClick={() => setStep(1)}>
              Go to Step 1
            </Button>
          }
        />
      ) : overviewQuery.isLoading && !ov ? (
        <PageSkeleton />
      ) : overviewQuery.error && !ov ? (
        <QueryError error={overviewQuery.error} onRetry={() => void overviewQuery.refetch()} />
      ) : step === 2 ? (
        <Card>
          <CardHeader
            title="Step 2 · Enable Repositories for Coding Tasks"
            description="PR reviews run automatically on installed repositories. Toggle which repositories also allow autonomous issue-to-PR tasks."
            actions={
              <SearchInput
                value={repoQuery}
                onChange={setRepoQuery}
                placeholder="Filter repositories…"
              />
            }
          />
          <div className="max-h-96 divide-y divide-border overflow-y-auto">
            {filteredRepos.length === 0 ? (
              <div className="px-5 py-10 text-center text-sm text-fg-subtle">
                No repositories match your search.
              </div>
            ) : (
              filteredRepos.map((repo) => (
                <div
                  key={repo.id}
                  className="flex flex-wrap items-center justify-between gap-3 px-5 py-3.5"
                >
                  <div className="min-w-0 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono text-sm font-medium text-fg">
                        {repo.full_name}
                      </span>
                      <StatusBadge status={repo.embedding_status} />
                      {Object.keys(repo.overrides || {}).length > 0 && (
                        <Badge tone="info">Custom overrides</Badge>
                      )}
                    </div>
                    <div className="text-xs text-fg-subtle">
                      Branch: <code className="font-mono">{repo.default_branch}</code> ·{" "}
                      {repo.indexed_files} files indexed
                    </div>
                  </div>
                  <Switch
                    aria-label={`Enable tasks for ${repo.full_name}`}
                    checked={repo.task_enabled}
                    disabled={!isAdmin || toggleRepoMut.isPending}
                    onCheckedChange={() => toggleRepoMut.mutate(repo)}
                  />
                </div>
              ))
            )}
          </div>
          <CardFooter className="justify-between">
            <Button icon={ArrowLeft} onClick={() => setStep(1)}>
              Back
            </Button>
            <div className="flex items-center gap-3">
              <span className="text-xs text-fg-subtle">{enabledCount} enabled</span>
              <Button variant="primary" iconRight={ArrowRight} onClick={() => setStep(3)}>
                Continue to Models & Budget
              </Button>
            </div>
          </CardFooter>
        </Card>
      ) : (
        <Card>
          <CardHeader
            title="Step 3 · Choose Default Models & Spend Guardrails"
            description="Start PR reviews in Shadow mode to measure precision before posting comments on GitHub. You can customize per-repo settings anytime."
          />
          <CardBody>
            <div className="grid grid-cols-1 gap-5 sm:grid-cols-2 lg:grid-cols-3">
              <Field label="Review Mode" hint="Shadow records findings without posting to PRs">
                <Select
                  value={reviewMode}
                  disabled={!isAdmin}
                  onChange={(e) => setReviewMode(e.target.value)}
                >
                  <option value="shadow">Shadow (record only)</option>
                  <option value="live">Live (post to GitHub)</option>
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
              <Field label="Max USD per Run" error={perRunErr}>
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
              <Field label="Monthly Spend Ceiling (USD)" error={ceilErr}>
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
            </div>
          </CardBody>
          <CardFooter className="justify-between">
            <Button icon={ArrowLeft} onClick={() => setStep(2)}>
              Back
            </Button>
            <div className="flex items-center gap-2">
              <Link to="/settings" className="text-xs text-fg-muted hover:text-fg">
                Skip to Settings
              </Link>
              <Button
                variant="primary"
                icon={Check}
                loading={saveBudgetMut.isPending}
                disabled={!!ceilErr || !!perRunErr}
                disabledReason={adminReason}
                onClick={() => saveBudgetMut.mutate()}
              >
                Finish Setup
              </Button>
            </div>
          </CardFooter>
        </Card>
      )}
    </div>
  );
}
