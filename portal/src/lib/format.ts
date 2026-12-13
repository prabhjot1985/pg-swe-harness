/** Locale-aware formatting helpers (Intl-based). */

const locale = typeof navigator !== "undefined" ? navigator.language : "en-US";

const usdFmt = new Map<number, Intl.NumberFormat>();
function usdFormatter(digits: number) {
  let f = usdFmt.get(digits);
  if (!f) {
    f = new Intl.NumberFormat(locale, {
      style: "currency",
      currency: "USD",
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    });
    usdFmt.set(digits, f);
  }
  return f;
}

export function toNumber(v: string | number | null | undefined): number {
  const n = Number(v ?? 0);
  return Number.isFinite(n) ? n : 0;
}

export function fmtUsd(v: string | number | null | undefined, digits = 2): string {
  const n = toNumber(v);
  if (n > 0 && n < 0.01 && digits === 2) return usdFormatter(4).format(n);
  return usdFormatter(digits).format(n);
}

const numFmt = new Intl.NumberFormat(locale);
const compactFmt = new Intl.NumberFormat(locale, { notation: "compact", maximumFractionDigits: 1 });

export function fmtNum(n: number | null | undefined): string {
  return numFmt.format(n ?? 0);
}

/** 1.2M, 34K — for token counts in dense layouts. Full value belongs in a tooltip. */
export function fmtCompact(n: number | null | undefined): string {
  return compactFmt.format(n ?? 0);
}

export function fmtPct(r: number | null | undefined, digits = 1): string {
  if (r == null || !Number.isFinite(r)) return "—";
  return `${(r * 100).toFixed(digits)}%`;
}

const rtf = new Intl.RelativeTimeFormat(locale, { numeric: "auto", style: "short" });

export function fmtRelative(iso: string | null | undefined, now = Date.now()): string {
  if (!iso) return "—";
  const t = new Date(iso).getTime();
  if (Number.isNaN(t)) return "—";
  const diff = Math.round((t - now) / 1000);
  const abs = Math.abs(diff);
  if (abs < 45) return diff <= 0 ? "just now" : "in a few seconds";
  if (abs < 3600) return rtf.format(Math.round(diff / 60), "minute");
  if (abs < 86400) return rtf.format(Math.round(diff / 3600), "hour");
  if (abs < 86400 * 30) return rtf.format(Math.round(diff / 86400), "day");
  if (abs < 86400 * 365) return rtf.format(Math.round(diff / (86400 * 30)), "month");
  return rtf.format(Math.round(diff / (86400 * 365)), "year");
}

const absFmt = new Intl.DateTimeFormat(locale, {
  dateStyle: "medium",
  timeStyle: "medium",
});
const dateFmt = new Intl.DateTimeFormat(locale, { month: "short", day: "numeric" });

export function fmtAbsolute(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "—" : absFmt.format(d);
}

export function fmtDate(iso: string | Date | null | undefined): string {
  if (!iso) return "—";
  const d = typeof iso === "string" ? new Date(iso) : iso;
  return Number.isNaN(d.getTime()) ? "—" : dateFmt.format(d);
}

export function fmtDuration(ms: number | null | undefined): string {
  if (ms == null || !Number.isFinite(ms) || ms < 0) return "—";
  const s = Math.round(ms / 1000);
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ${s % 60}s`;
  const h = Math.floor(m / 60);
  return `${h}h ${m % 60}m`;
}

export function durationBetween(start: string | null | undefined, end?: string | null): number | null {
  if (!start) return null;
  const a = new Date(start).getTime();
  const b = end ? new Date(end).getTime() : Date.now();
  if (Number.isNaN(a) || Number.isNaN(b)) return null;
  return b - a;
}

/** Percentage change between two values; null when not meaningful. */
export function pctChange(curr: number, prev: number): number | null {
  if (!Number.isFinite(curr) || !Number.isFinite(prev) || prev === 0) return null;
  return (curr - prev) / prev;
}

export function pluralize(n: number, singular: string, plural = `${singular}s`) {
  return `${fmtNum(n)} ${n === 1 ? singular : plural}`;
}
