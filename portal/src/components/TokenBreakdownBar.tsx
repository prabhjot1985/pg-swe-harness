import { fmtNum, fmtPct } from "../api/client";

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
    { label: "Uncached input", value: uncachedInput, color: "bg-amber-500" },
    { label: "Cached input", value: cachedInput, color: "bg-emerald-500" },
    { label: "Visible output", value: visibleOutput, color: "bg-indigo-400" },
    { label: "Thinking tokens", value: thinking, color: "bg-sky-400" },
    ...(embedding > 0 ? [{ label: "Embeddings", value: embedding, color: "bg-zinc-400" }] : []),
  ];

  return (
    <div className="space-y-3">
      <div className="flex h-2.5 w-full overflow-hidden rounded-full bg-zinc-800">
        {items.map((item) => (
          <div
            key={item.label}
            className={item.color}
            style={{ width: pct(item.value) }}
            title={`${item.label}: ${fmtNum(item.value)}`}
          />
        ))}
      </div>
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
        {items.map((item) => (
          <div key={item.label} className="rounded-lg border border-zinc-800 bg-zinc-950/60 px-3 py-2">
            <div className="flex items-center gap-1.5 text-xs text-zinc-400">
              <span className={`h-2 w-2 rounded-full ${item.color}`} />
              {item.label}
            </div>
            <div className="mt-1 font-mono text-sm font-semibold text-zinc-100 tabular-nums">
              {fmtNum(item.value)}
            </div>
          </div>
        ))}
        <div className="rounded-lg border border-zinc-800 bg-zinc-950/60 px-3 py-2">
          <div className="text-xs text-zinc-400">Cache hit / calls</div>
          <div className="mt-1 font-mono text-sm font-semibold text-emerald-300 tabular-nums">
            {fmtPct(cacheHitRate)}
            {calls != null ? <span className="text-zinc-400"> · {fmtNum(calls)}</span> : null}
          </div>
        </div>
      </div>
    </div>
  );
}
