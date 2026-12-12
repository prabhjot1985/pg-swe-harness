import { useEffect, useRef, useState } from "react";
import { Check, ChevronDown, Moon, Palette, Sun } from "lucide-react";
import { ThemeOption, useTheme } from "../context/ThemeContext";

interface ThemeSwitcherProps {
  variant?: "popover" | "grid";
  placement?: "up" | "down";
  className?: string;
}

function SwatchDots({ swatches }: { swatches: ThemeOption["swatches"] }) {
  return (
    <span className="inline-flex items-center -space-x-1" aria-hidden="true">
      {swatches.map((hex, idx) => (
        <span
          key={idx}
          className="h-2.5 w-2.5 rounded-full border border-zinc-700"
          style={{ backgroundColor: hex }}
        />
      ))}
    </span>
  );
}

export function ThemeSwitcher({
  variant = "popover",
  placement = "up",
  className = "",
}: ThemeSwitcherProps) {
  const { theme, themeOption, setTheme, themes } = useTheme();
  const [open, setOpen] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    function onPointerDown(e: MouseEvent) {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    }
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") {
        setOpen(false);
      }
    }
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [open]);

  if (variant === "grid") {
    return (
      <div className={`grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-5 ${className}`}>
        {themes.map((t) => {
          const active = t.id === theme;
          return (
            <button
              key={t.id}
              type="button"
              onClick={() => setTheme(t.id)}
              aria-pressed={active}
              className={`group flex flex-col rounded-lg border p-3 text-left transition ${
                active
                  ? "border-emerald-500 bg-emerald-500/10 ring-1 ring-emerald-500/40"
                  : "border-zinc-800 bg-zinc-950/70 hover:border-zinc-700 hover:bg-zinc-800/50"
              }`}
            >
              <div className="flex w-full items-center justify-between gap-2">
                <div className="flex h-5 w-16 overflow-hidden rounded border border-zinc-700">
                  {t.swatches.map((hex, i) => (
                    <span key={i} className="flex-1" style={{ backgroundColor: hex }} />
                  ))}
                </div>
                <span className="inline-flex items-center gap-1 rounded border border-zinc-700 bg-zinc-900 px-1.5 py-0.5 text-[10px] font-medium uppercase text-zinc-400">
                  {t.mode === "light" ? (
                    <Sun className="h-2.5 w-2.5 text-amber-400" />
                  ) : (
                    <Moon className="h-2.5 w-2.5 text-sky-400" />
                  )}
                  {t.mode}
                </span>
              </div>
              <div className="mt-2.5 flex items-center justify-between">
                <span className="text-xs font-semibold text-zinc-100">{t.label}</span>
                {active && <Check className="h-3.5 w-3.5 text-emerald-400" />}
              </div>
              <span className="mt-0.5 text-[11px] text-zinc-400">{t.description}</span>
            </button>
          );
        })}
      </div>
    );
  }

  const ModeIcon = themeOption.mode === "light" ? Sun : Moon;
  const menuPos =
    placement === "up"
      ? "bottom-full left-0 right-0 mb-2"
      : "top-full right-0 mt-2 w-60";

  return (
    <div ref={containerRef} className={`relative ${className}`}>
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={`Theme: ${themeOption.label}`}
        className="flex w-full items-center justify-between gap-2 rounded-lg border border-zinc-700 bg-zinc-900/90 px-2.5 py-1.5 text-xs font-medium text-zinc-200 transition hover:bg-zinc-800 focus:border-emerald-500 focus:outline-none"
      >
        <span className="flex min-w-0 items-center gap-2">
          <Palette className="h-3.5 w-3.5 shrink-0 text-emerald-400" />
          <span className="truncate">{themeOption.label}</span>
        </span>
        <span className="flex shrink-0 items-center gap-1.5">
          <SwatchDots swatches={themeOption.swatches} />
          <ModeIcon className="h-3 w-3 text-zinc-400" />
          <ChevronDown
            className={`h-3 w-3 text-zinc-400 transition-transform ${open ? "rotate-180" : ""}`}
          />
        </span>
      </button>

      {open && (
        <div
          role="listbox"
          aria-label="Select portal theme"
          className={`absolute z-50 rounded-xl border border-zinc-700 bg-zinc-900 p-1.5 shadow-2xl ${menuPos}`}
        >
          <div className="px-2 py-1 text-[10px] font-semibold uppercase tracking-wider text-zinc-400">
            UX Theme
          </div>
          <div className="space-y-0.5">
            {themes.map((t) => {
              const active = t.id === theme;
              return (
                <button
                  key={t.id}
                  type="button"
                  role="option"
                  aria-selected={active}
                  onClick={() => {
                    setTheme(t.id);
                    setOpen(false);
                  }}
                  className={`flex w-full items-center justify-between gap-2 rounded-lg px-2 py-1.5 text-left text-xs transition ${
                    active
                      ? "bg-emerald-500/15 text-zinc-100"
                      : "text-zinc-300 hover:bg-zinc-800 hover:text-zinc-100"
                  }`}
                >
                  <span className="flex min-w-0 items-center gap-2">
                    <SwatchDots swatches={t.swatches} />
                    <span className="min-w-0">
                      <span className="block font-medium leading-tight">{t.label}</span>
                      <span className="block truncate text-[10px] text-zinc-400">
                        {t.description}
                      </span>
                    </span>
                  </span>
                  {active && <Check className="h-3.5 w-3.5 shrink-0 text-emerald-400" />}
                </button>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}
