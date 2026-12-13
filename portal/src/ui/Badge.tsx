import React from "react";
import {
  AlertOctagon,
  Ban,
  CheckCircle2,
  CircleDashed,
  CircleDot,
  Clock,
  Eye,
  GitMerge,
  GitPullRequestClosed,
  Loader2,
  PauseCircle,
  Radio,
  RotateCw,
  Wallet,
  XCircle,
} from "lucide-react";
import { cn } from "./cn";
import type { Tone } from "./Banner";
import { Tooltip } from "./Tooltip";

const TONE_CLS: Record<Tone, string> = {
  success: "bg-success/10 text-success-fg ring-success/25",
  info: "bg-info/10 text-info-fg ring-info/25",
  warning: "bg-warning/12 text-warning-fg ring-warning/30",
  danger: "bg-danger/10 text-danger-fg ring-danger/25",
  neutral: "bg-surface-2 text-fg-muted ring-border-strong/60",
};

export function Badge({
  tone = "neutral",
  children,
  icon: Icon,
  className,
  pulse,
  title,
  mono,
}: {
  tone?: Tone;
  children: React.ReactNode;
  icon?: React.ComponentType<{ className?: string }>;
  className?: string;
  pulse?: boolean;
  title?: string;
  mono?: boolean;
}) {
  return (
    <span
      title={title}
      className={cn(
        "inline-flex max-w-full items-center gap-1 rounded-md px-1.5 py-0.5 text-[11px] font-medium leading-4 whitespace-nowrap ring-1 ring-inset",
        TONE_CLS[tone],
        mono && "font-mono",
        className
      )}
    >
      {pulse ? (
        <span className="relative flex h-1.5 w-1.5" aria-hidden>
          <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-current opacity-60" />
          <span className="relative inline-flex h-1.5 w-1.5 rounded-full bg-current" />
        </span>
      ) : Icon ? (
        <Icon className="h-3 w-3 shrink-0" aria-hidden />
      ) : null}
      <span className="truncate">{children}</span>
    </span>
  );
}

interface StatusMeta {
  label: string;
  tone: Tone;
  icon?: React.ComponentType<{ className?: string }>;
  pulse?: boolean;
  hint?: string;
}

/** Map raw backend enum values to human labels, tones, and icons. */
const STATUS: Record<string, StatusMeta> = {
  // review mode
  live: { label: "Live", tone: "success", icon: Radio, hint: "Findings are posted to pull requests" },
  shadow: { label: "Shadow", tone: "warning", icon: Eye, hint: "Findings are recorded but not posted" },
  // generic success
  ready: { label: "Ready", tone: "success", icon: CheckCircle2 },
  succeeded: { label: "Succeeded", tone: "success", icon: CheckCircle2 },
  passed: { label: "Passed", tone: "success", icon: CheckCircle2 },
  done: { label: "Done", tone: "success", icon: CheckCircle2 },
  active: { label: "Active", tone: "success", icon: CheckCircle2 },
  enabled: { label: "Enabled", tone: "success", icon: CheckCircle2 },
  valid: { label: "Valid", tone: "success", icon: CheckCircle2 },
  pr_merged: { label: "Merged", tone: "success", icon: GitMerge },
  reviewed: { label: "Reviewed", tone: "success", icon: CheckCircle2 },
  configured: { label: "Configured", tone: "success", icon: CheckCircle2 },
  // in progress
  running: { label: "Running", tone: "info", pulse: true },
  starting: { label: "Starting", tone: "info", pulse: true },
  launched: { label: "Launched", tone: "info", pulse: true },
  backfilling: { label: "Indexing", tone: "info", pulse: true },
  reviewing: { label: "Reviewing", tone: "info", pulse: true },
  planning: { label: "Planning", tone: "info", icon: Loader2 },
  implementing: { label: "Implementing", tone: "info", icon: Loader2 },
  cloning: { label: "Cloning", tone: "info", icon: Loader2 },
  setup: { label: "Setup", tone: "info", icon: Loader2 },
  verifying: { label: "Verifying", tone: "info", icon: Loader2 },
  guardrails: { label: "Guardrails", tone: "info", icon: Loader2 },
  publishing: { label: "Publishing", tone: "info", icon: Loader2 },
  reporting: { label: "Reporting", tone: "info", icon: Loader2 },
  // waiting
  queued: { label: "Queued", tone: "warning", icon: Clock },
  pending: { label: "Pending", tone: "warning", icon: CircleDashed },
  iterating: { label: "Iterating", tone: "warning", icon: RotateCw },
  awaiting_review: { label: "Awaiting review", tone: "warning", icon: PauseCircle },
  nit: { label: "Nit", tone: "warning" },
  medium: { label: "Medium", tone: "warning" },
  tool: { label: "Tool", tone: "warning" },
  // failure
  failed: { label: "Failed", tone: "danger", icon: XCircle },
  error: { label: "Error", tone: "danger", icon: XCircle },
  dead: { label: "Dead", tone: "danger", icon: AlertOctagon },
  rejected: { label: "Rejected", tone: "danger", icon: XCircle },
  timed_out: { label: "Timed out", tone: "danger", icon: Clock },
  budget_exceeded: { label: "Over budget", tone: "danger", icon: Wallet },
  budget_exhausted: { label: "Budget exhausted", tone: "danger", icon: Wallet },
  invalid: { label: "Invalid", tone: "danger", icon: XCircle },
  high: { label: "High", tone: "danger" },
  critical: { label: "Critical", tone: "danger", icon: AlertOctagon },
  // neutral
  low: { label: "Low", tone: "neutral" },
  info: { label: "Info", tone: "neutral" },
  status: { label: "Status", tone: "neutral", icon: CircleDot },
  step: { label: "Step", tone: "neutral", icon: CircleDot },
  cancelled: { label: "Cancelled", tone: "neutral", icon: Ban },
  pr_closed: { label: "PR closed", tone: "neutral", icon: GitPullRequestClosed },
  deprecated: { label: "Deprecated", tone: "neutral", icon: Ban },
  superseded: { label: "Superseded", tone: "neutral" },
  disabled: { label: "Disabled", tone: "neutral" },
  not_configured: { label: "Not configured", tone: "neutral" },
  suspended: { label: "Suspended", tone: "danger", icon: Ban },
};

export function statusMeta(status: string | null | undefined): StatusMeta {
  const key = (status ?? "unknown").toLowerCase();
  return (
    STATUS[key] ?? {
      label: key.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase()),
      tone: "neutral",
    }
  );
}

export function statusLabel(status: string | null | undefined): string {
  return statusMeta(status).label;
}

export function StatusBadge({
  status,
  className,
  showRawInTooltip = true,
}: {
  status: string | null | undefined;
  className?: string;
  showRawInTooltip?: boolean;
}) {
  const m = statusMeta(status);
  const badge = (
    <Badge tone={m.tone} icon={m.icon} pulse={m.pulse} className={className}>
      {m.label}
    </Badge>
  );
  const tip = [m.hint, showRawInTooltip && status ? `status: ${status}` : null].filter(Boolean).join(" · ");
  return tip ? (
    <Tooltip content={tip}>
      <span className="inline-flex" tabIndex={-1}>
        {badge}
      </span>
    </Tooltip>
  ) : (
    badge
  );
}
