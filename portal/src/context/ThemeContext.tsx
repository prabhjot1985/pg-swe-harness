import React, { createContext, useContext, useEffect, useState } from "react";

export type ThemeId = "obsidian" | "daylight" | "midnight" | "nord" | "sunset";

export const THEME_STORAGE_KEY = "pg-swe-harness.theme";

export interface ThemeOption {
  id: ThemeId;
  label: string;
  description: string;
  mode: "dark" | "light";
  swatches: [string, string, string];
}

export const THEMES: readonly ThemeOption[] = [
  {
    id: "obsidian",
    label: "Obsidian",
    description: "Default zinc & emerald dark",
    mode: "dark",
    swatches: ["#09090b", "#18181b", "#10b981"],
  },
  {
    id: "daylight",
    label: "Daylight",
    description: "Crisp light slate & emerald",
    mode: "light",
    swatches: ["#f8fafc", "#ffffff", "#059669"],
  },
  {
    id: "midnight",
    label: "Midnight",
    description: "Deep navy & teal-cyan",
    mode: "dark",
    swatches: ["#070b14", "#0f172a", "#14b8a6"],
  },
  {
    id: "nord",
    label: "Nord",
    description: "Arctic polar night & frost",
    mode: "dark",
    swatches: ["#242933", "#2e3440", "#5e9ea0"],
  },
  {
    id: "sunset",
    label: "Sunset",
    description: "Warm stone & jade",
    mode: "dark",
    swatches: ["#12100e", "#1c1917", "#10b981"],
  },
] as const;

const THEME_MAP: Record<ThemeId, ThemeOption> = Object.fromEntries(
  THEMES.map((t) => [t.id, t])
) as Record<ThemeId, ThemeOption>;

export function resolveInitialTheme(): ThemeId {
  if (typeof window === "undefined") return "obsidian";
  try {
    const saved = window.localStorage.getItem(THEME_STORAGE_KEY);
    if (saved && saved in THEME_MAP) {
      return saved as ThemeId;
    }
  } catch {
    // Ignore storage access errors (private browsing / restricted storage).
  }
  return "obsidian";
}

export function applyTheme(id: ThemeId): void {
  if (typeof document === "undefined") return;
  const option = THEME_MAP[id] ?? THEME_MAP.obsidian;
  const root = document.documentElement;
  root.dataset.theme = option.id;
  root.classList.toggle("dark", option.mode === "dark");
  root.style.colorScheme = option.mode;
}

interface ThemeContextValue {
  theme: ThemeId;
  themeOption: ThemeOption;
  setTheme: (id: ThemeId) => void;
  themes: readonly ThemeOption[];
}

const ThemeContext = createContext<ThemeContextValue | null>(null);

export function ThemeProvider({ children }: { children: React.ReactNode }) {
  const [theme, setThemeState] = useState<ThemeId>(resolveInitialTheme);

  useEffect(() => {
    applyTheme(theme);
    try {
      window.localStorage.setItem(THEME_STORAGE_KEY, theme);
    } catch {
      // Ignore storage write errors.
    }
  }, [theme]);

  const setTheme = (id: ThemeId) => {
    if (id in THEME_MAP) {
      setThemeState(id);
    }
  };

  return (
    <ThemeContext.Provider
      value={{
        theme,
        themeOption: THEME_MAP[theme],
        setTheme,
        themes: THEMES,
      }}
    >
      {children}
    </ThemeContext.Provider>
  );
}

export function useTheme(): ThemeContextValue {
  const ctx = useContext(ThemeContext);
  if (!ctx) {
    throw new Error("useTheme must be used inside ThemeProvider");
  }
  return ctx;
}
