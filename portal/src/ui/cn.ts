export type ClassValue = string | false | null | undefined | 0;

/** Tiny class joiner (no runtime deps). */
export function cn(...parts: ClassValue[]): string {
  return parts.filter(Boolean).join(" ");
}
