import { fmtCompact, fmtNum, fmtPct } from "../api/client";
import { Tooltip } from "../ui";

interface Props {
  uncachedInput: number;
  cachedInput: number;
  visibleOutput: number;
  thinking: number;
  embedding?: number;
  calls?: number;
  cacheHitRate: number | null;
}

export function TokenBreakdownBar({
  uncachedInput,
  cachedInput,
  visibleOutput,
  thinking,
  embedding = 0,
  calls,
  cacheHitRate,
}: Props) {
  const total = Math.max(1, uncachedInput + cachedInput + visibleOutput + thinking + embedding);
  const pct = (n: number) => `${((n / total) * 100).toFixed(2)}%`;

  const items = [
    { label: "Uncached input", value: uncachedInput, color: "bg-warning" },
    { label: "Cached input", value: cachedInput, color: "bg-success" },
    { label: "Visible output", value: visibleOutput, color: "bg-accent" },
    { label: "Thinking tokens", value: thinking, color: "bg-info" },
    ...(embedding > 0 ? [{ label: "Embeddings", value: embedding, color: "bg-neutral" }] : []),
  ];

  return (
    <div className="space-y-3">
      <div className="flex h-2.5 w-full overflow-hidden rounded-full bg-surface-3">
        {items.map((item) => (
          <Tooltip key={item.label} content={`${item.label}: ${fmtNum(item.value)}`}>
            <div className={item.color} style={{ width: pct(item.value) }} />
          </Tooltip>
        ))}
      </div>
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
        {items.map((item) => (
          <div key={item.label} className="rounded-lg border border-border bg-surface-2/60 px-3 py-2.5">
            <div className="flex items-center gap-1.5 text-xs text-fg-muted">
              <span className={`h-2 w-2 rounded-full ${item.color}`} aria-hidden />
              {item.label}
            </div>
            <Tooltip content={fmtNum(item.value)}>
              <div className="mt-1 font-mono text-sm font-semibold text-fg tabular" tabIndex={0}>
                {fmtCompact(item.value)}
              </div>
            </Tooltip>
          </div>
        ))}
        <div className="rounded-lg border border-border bg-surface-2/60 px-3 py-2.5">
          <div className="text-xs text-fg-muted">Cache hit / calls</div>
          <div className="mt-1 font-mono text-sm font-semibold text-success-fg tabular">
            {fmtPct(cacheHitRate)}
            {calls != null ? <span className="text-fg-muted"> · {fmtNum(calls)}</span> : null}
          </div>
        </div>
      </div>
    </div>
  );
}
