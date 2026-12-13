import { useSyncExternalStore } from "react";
import { fmtAbsolute, fmtRelative } from "../lib/format";
import { cn } from "./cn";
import { Tooltip } from "./Tooltip";

// One shared 15s ticker so every relative timestamp stays fresh without N intervals.
let now = Date.now();
const listeners = new Set<() => void>();
let timer: ReturnType<typeof setInterval> | null = null;
function subscribe(cb: () => void) {
  listeners.add(cb);
  if (!timer) {
    timer = setInterval(() => {
      now = Date.now();
      listeners.forEach((l) => l());
    }, 15_000);
  }
  return () => {
    listeners.delete(cb);
    if (!listeners.size && timer) {
      clearInterval(timer);
      timer = null;
    }
  };
}
export function useNow() {
  return useSyncExternalStore(subscribe, () => now, () => now);
}

/** Relative time with the absolute, locale-formatted timestamp on hover. */
export function Timestamp({ iso, className, prefix }: { iso: string | null | undefined; className?: string; prefix?: string }) {
  const t = useNow();
  if (!iso) return <span className={cn("text-fg-subtle", className)}>—</span>;
  return (
    <Tooltip content={fmtAbsolute(iso)}>
      <time dateTime={iso} className={cn("whitespace-nowrap", className)} tabIndex={0}>
        {prefix}
        {fmtRelative(iso, t)}
      </time>
    </Tooltip>
  );
}
