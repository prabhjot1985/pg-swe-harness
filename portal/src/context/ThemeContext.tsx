import React, { createContext, useCallback, useContext, useEffect, useState } from "react";

/**
 * Theme preference. "system" follows `prefers-color-scheme`. Midnight / Nord / Sunset are
 * optional dark palettes kept for teams that like them; Light / Dark / System are the
 * primary, supported options.
 */
export type ThemeId = "system" | "light" | "dark" | "midnight" | "nord" | "sunset";
export type ResolvedTheme = Exclude<ThemeId, "system">;
export type Density = "comfortable" | "compact";

export const THEME_STORAGE_KEY = "agentharness.theme";
export const DENSITY_STORAGE_KEY = "agentharness.density";
const LEGACY_THEME_KEY = "pg-swe-harness.theme";

export interface ThemeOption {
  id: ThemeId;
  label: string;
  description: string;
  group: "primary" | "palette";
  swatches: [string, string, string];
}

export const THEMES: readonly ThemeOption[] = [
  { id: "system", label: "System", description: "Match your OS setting", group: "primary", swatches: ["#f6f7f9", "#12151c", "#6366f1"] },
  { id: "light", label: "Light", description: "Bright, high-contrast", group: "primary", swatches: ["#f6f7f9", "#ffffff", "#4f46e5"] },
  { id: "dark", label: "Dark", description: "Low-glare for long sessions", group: "primary", swatches: ["#0b0d12", "#12151c", "#6366f1"] },
  { id: "midnight", label: "Midnight", description: "Deep navy & teal", group: "palette", swatches: ["#070b14", "#0d1424", "#14b8a6"] },
  { id: "nord", label: "Nord", description: "Arctic polar night", group: "palette", swatches: ["#242933", "#2e3440", "#88c0d0"] },
  { id: "sunset", label: "Sunset", description: "Warm stone & orange", group: "palette", swatches: ["#12100e", "#1c1917", "#f97316"] },
] as const;

const VALID = new Set<ThemeId>(THEMES.map((t) => t.id));
const LEGACY_MAP: Record<string, ThemeId> = { obsidian: "dark", daylight: "light" };

function readStorage(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

function writeStorage(key: string, value: string) {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    // storage unavailable (private mode) — preference is per-session only
  }
}

export function resolveInitialTheme(): ThemeId {
  if (typeof window === "undefined") return "system";
  const saved = readStorage(THEME_STORAGE_KEY);
  if (saved && VALID.has(saved as ThemeId)) return saved as ThemeId;
  const legacy = readStorage(LEGACY_THEME_KEY);
  if (legacy) {
    if (LEGACY_MAP[legacy]) return LEGACY_MAP[legacy];
    if (VALID.has(legacy as ThemeId)) return legacy as ThemeId;
  }
  return "system";
}

function systemPrefersDark(): boolean {
  return typeof window !== "undefined" && !!window.matchMedia?.("(prefers-color-scheme: dark)").matches;
}

export function resolveTheme(id: ThemeId): ResolvedTheme {
  if (id === "system") return systemPrefersDark() ? "dark" : "light";
  return id;
}

export function applyTheme(id: ThemeId): ResolvedTheme {
  const resolved = resolveTheme(id);
  if (typeof document === "undefined") return resolved;
  const root = document.documentElement;
  root.dataset.theme = resolved;
  const isLight = resolved === "light";
  root.classList.toggle("dark", !isLight);
  root.style.colorScheme = isLight ? "light" : "dark";
  return resolved;
}

interface ThemeContextValue {
  theme: ThemeId;
  resolvedTheme: ResolvedTheme;
  isDark: boolean;
  setTheme: (id: ThemeId) => void;
  themes: readonly ThemeOption[];
  density: Density;
  setDensity: (d: Density) => void;
}

const ThemeContext = createContext<ThemeContextValue | null>(null);

export function ThemeProvider({ children }: { children: React.ReactNode }) {
  const [theme, setThemeState] = useState<ThemeId>(resolveInitialTheme);
  const [resolvedTheme, setResolved] = useState<ResolvedTheme>(() => resolveTheme(resolveInitialTheme()));
  const [density, setDensityState] = useState<Density>(() =>
    readStorage(DENSITY_STORAGE_KEY) === "compact" ? "compact" : "comfortable"
  );

  useEffect(() => {
    setResolved(applyTheme(theme));
    writeStorage(THEME_STORAGE_KEY, theme);
    if (theme !== "system") return;
    const mq = window.matchMedia?.("(prefers-color-scheme: dark)");
    if (!mq) return;
    const onChange = () => setResolved(applyTheme("system"));
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, [theme]);

  useEffect(() => {
    document.documentElement.dataset.density = density;
    writeStorage(DENSITY_STORAGE_KEY, density);
  }, [density]);

  const setTheme = useCallback((id: ThemeId) => {
    if (VALID.has(id)) setThemeState(id);
  }, []);

  return (
    <ThemeContext.Provider
      value={{
        theme,
        resolvedTheme,
        isDark: resolvedTheme !== "light",
        setTheme,
        themes: THEMES,
        density,
        setDensity: setDensityState,
      }}
    >
      {children}
    </ThemeContext.Provider>
  );
}

export function useTheme(): ThemeContextValue {
  const ctx = useContext(ThemeContext);
  if (!ctx) throw new Error("useTheme must be used inside ThemeProvider");
  return ctx;
}
