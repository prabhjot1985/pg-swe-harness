const STYLES: Record<string, string> = {
  live: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
  ready: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
  succeeded: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
  passed: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
  pr_merged: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
  valid: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
  active: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
  done: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",

  running: "bg-sky-500/15 text-sky-300 border-sky-500/30",
  starting: "bg-sky-500/15 text-sky-300 border-sky-500/30",
  launched: "bg-sky-500/15 text-sky-300 border-sky-500/30",
  planning: "bg-sky-500/15 text-sky-300 border-sky-500/30",
  implementing: "bg-sky-500/15 text-sky-300 border-sky-500/30",
  reporting: "bg-sky-500/15 text-sky-300 border-sky-500/30",
  guardrails: "bg-sky-500/15 text-sky-300 border-sky-500/30",
  publishing: "bg-sky-500/15 text-sky-300 border-sky-500/30",
  backfilling: "bg-sky-500/15 text-sky-300 border-sky-500/30",
  cloning: "bg-sky-500/15 text-sky-300 border-sky-500/30",
  setup: "bg-sky-500/15 text-sky-300 border-sky-500/30",
  verifying: "bg-sky-500/15 text-sky-300 border-sky-500/30",

  shadow: "bg-amber-500/15 text-amber-300 border-amber-500/30",
  tool: "bg-amber-500/15 text-amber-300 border-amber-500/30",
  queued: "bg-amber-500/15 text-amber-300 border-amber-500/30",
  pending: "bg-amber-500/15 text-amber-300 border-amber-500/30",
  iterating: "bg-amber-500/15 text-amber-300 border-amber-500/30",
  awaiting_review: "bg-amber-500/15 text-amber-300 border-amber-500/30",
  nit: "bg-amber-500/15 text-amber-300 border-amber-500/30",
  medium: "bg-amber-500/15 text-amber-300 border-amber-500/30",

  failed: "bg-rose-500/15 text-rose-300 border-rose-500/30",
  error: "bg-rose-500/15 text-rose-300 border-rose-500/30",
  dead: "bg-rose-500/15 text-rose-300 border-rose-500/30",
  rejected: "bg-rose-500/15 text-rose-300 border-rose-500/30",
  timed_out: "bg-rose-500/15 text-rose-300 border-rose-500/30",
  budget_exceeded: "bg-rose-500/15 text-rose-300 border-rose-500/30",
  budget_exhausted: "bg-rose-500/15 text-rose-300 border-rose-500/30",
  invalid: "bg-rose-500/15 text-rose-300 border-rose-500/30",
  high: "bg-rose-500/15 text-rose-300 border-rose-500/30",
  critical: "bg-rose-500/20 text-rose-200 border-rose-500/40",

  status: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
  step: "bg-zinc-700/40 text-zinc-300 border-zinc-600/40",
  cancelled: "bg-zinc-700/40 text-zinc-300 border-zinc-600/40",
  pr_closed: "bg-zinc-700/40 text-zinc-300 border-zinc-600/40",
  deprecated: "bg-zinc-700/40 text-zinc-400 border-zinc-600/40",
  superseded: "bg-zinc-700/40 text-zinc-400 border-zinc-600/40",
  not_configured: "bg-zinc-800 text-zinc-400 border-zinc-700",
};

export function StatusBadge({ status }: { status: string | null | undefined }) {
  const key = (status ?? "unknown").toLowerCase();
  const cls = STYLES[key] ?? "bg-zinc-800 text-zinc-300 border-zinc-700";
  const pulse = key === "running" || key === "starting" || key === "backfilling";
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-xs font-medium ${cls}`}
    >
      {pulse && <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-current" />}
      {status ?? "unknown"}
    </span>
  );
}
