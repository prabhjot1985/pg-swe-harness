import React, { useState } from "react";
import {
  Activity,
  CheckCircle2,
  ChevronDown,
  Github,
  KeyRound,
  Lock,
  Monitor,
  Moon,
  ShieldCheck,
  Sun,
} from "lucide-react";
import { api } from "../api/client";
import { BRAND, BUILD } from "../brand";
import { useAuth } from "../context/AuthContext";
import { useTheme } from "../context/ThemeContext";
import { Badge, Banner, Button, Field, getErrorMessage, Input } from "../ui";
import { BrandMark } from "./BrandMark";

export function SignIn() {
  const { me, config, reload, sessionExpired, clearSessionExpired } = useAuth();
  const { theme, setTheme } = useTheme();
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const oauthEnabled = me?.oauth_enabled ?? config?.oauth_enabled ?? false;
  const operatorEnabled = me?.operator_login_enabled ?? config?.operator_login_enabled ?? true;
  const [showOperator, setShowOperator] = useState(!oauthEnabled);

  async function onSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      await api.loginOperator(token.trim());
      clearSessionExpired();
      await reload();
    } catch (err) {
      setError(getErrorMessage(err, "Failed to sign in"));
    } finally {
      setBusy(false);
    }
  }

  const cycleTheme = () => {
    const order = ["system", "light", "dark"] as const;
    const idx = order.indexOf(theme as (typeof order)[number]);
    setTheme(order[(idx + 1) % order.length]);
  };

  const ThemeIcon = theme === "light" ? Sun : theme === "dark" ? Moon : Monitor;

  return (
    <div className="relative flex min-h-screen bg-canvas text-fg">
      <div className="absolute top-4 right-4 z-10">
        <Button
          variant="ghost"
          size="sm"
          icon={ThemeIcon}
          onClick={cycleTheme}
          aria-label={`Switch theme (current: ${theme})`}
        >
          {theme === "system" ? "System" : theme === "light" ? "Light" : "Dark"}
        </Button>
      </div>

      {/* Left Brand Panel (desktop) */}
      <div className="hidden w-1/2 flex-col justify-between border-r border-border bg-surface p-12 lg:flex">
        <BrandMark subtitle="Enterprise Control Plane" />

        <div className="max-w-md space-y-6">
          <div className="space-y-3">
            <Badge tone="info" icon={ShieldCheck}>
              Isolated sandboxes · AES-256-GCM BYOK
            </Badge>
            <h1 className="text-3xl font-semibold tracking-tight text-fg">{BRAND.tagline}</h1>
            <p className="text-sm leading-relaxed text-fg-muted">
              Review pull requests, dispatch autonomous coding tasks in ephemeral sandboxes, govern
              team conventions, and enforce spend ceilings from one console.
            </p>
          </div>

          <ul className="space-y-3 text-sm text-fg-muted">
            <li className="flex items-start gap-2.5">
              <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-success-fg" aria-hidden />
              <span>Real-time SSE task logs, pipeline telemetry, and instant stop controls</span>
            </li>
            <li className="flex items-start gap-2.5">
              <Activity className="mt-0.5 h-4 w-4 shrink-0 text-info-fg" aria-hidden />
              <span>Per-repository model tiering, spend caps, and prompt-cache analytics</span>
            </li>
            <li className="flex items-start gap-2.5">
              <Lock className="mt-0.5 h-4 w-4 shrink-0 text-accent-fg" aria-hidden />
              <span>Installation-scoped RBAC with persistent audit logging</span>
            </li>
          </ul>
        </div>

        <div className="flex flex-wrap items-center gap-4 text-xs text-fg-subtle">
          <span>
            v{BUILD.version} ({BUILD.commit})
          </span>
          {BRAND.termsUrl && (
            <a href={BRAND.termsUrl} target="_blank" rel="noreferrer noopener" className="hover:text-fg">
              Terms
            </a>
          )}
          {BRAND.privacyUrl && (
            <a href={BRAND.privacyUrl} target="_blank" rel="noreferrer noopener" className="hover:text-fg">
              Privacy
            </a>
          )}
          {BRAND.statusUrl && (
            <a href={BRAND.statusUrl} target="_blank" rel="noreferrer noopener" className="hover:text-fg">
              Status
            </a>
          )}
        </div>
      </div>

      {/* Right Sign-In Form */}
      <div className="flex flex-1 flex-col items-center justify-center px-6 py-12">
        <div className="w-full max-w-md space-y-6">
          <div className="lg:hidden">
            <BrandMark subtitle="Tenant Portal" />
          </div>

          {sessionExpired && (
            <Banner tone="warning" title="Your session expired">
              Sign in again to continue where you left off.
            </Banner>
          )}

          <div className="rounded-2xl border border-border bg-surface p-8 shadow-card">
            <div className="space-y-1">
              <h2 className="text-xl font-semibold text-fg">Sign in to {BRAND.name}</h2>
              <p className="text-sm text-fg-muted">
                Access your organization installations, live runs, and settings.
              </p>
            </div>

            <div className="mt-6 space-y-5">
              {oauthEnabled && (
                <a
                  href="/auth/github/login"
                  className="flex h-10 w-full items-center justify-center gap-2 rounded-lg bg-accent px-4 text-sm font-medium text-on-accent shadow-sm transition-colors hover:bg-accent-hover"
                >
                  <Github className="h-4 w-4" aria-hidden />
                  Sign in with GitHub
                </a>
              )}

              {oauthEnabled && operatorEnabled && (
                <div>
                  <button
                    type="button"
                    onClick={() => setShowOperator((s) => !s)}
                    aria-expanded={showOperator}
                    className="flex w-full items-center justify-center gap-1.5 py-1 text-xs font-medium text-fg-muted hover:text-fg"
                  >
                    <span>Use operator token</span>
                    <ChevronDown
                      className={`h-3.5 w-3.5 transition-transform ${showOperator ? "rotate-180" : ""}`}
                      aria-hidden
                    />
                  </button>
                </div>
              )}

              {operatorEnabled && (showOperator || !oauthEnabled) && (
                <form onSubmit={onSubmit} className="space-y-4">
                  <Field
                    label="Operator Token"
                    hint={
                      <span>
                        Matches <code className="text-fg-muted">HARNESS_ADMIN_TOKEN</code> for local
                        or break-glass admin access.
                      </span>
                    }
                    error={error}
                  >
                    <Input
                      type="password"
                      required
                      value={token}
                      onChange={(e) => setToken(e.target.value)}
                      placeholder="Enter operator token…"
                      leadingIcon={KeyRound}
                      className="font-mono"
                    />
                  </Field>
                  <Button
                    type="submit"
                    variant={oauthEnabled ? "secondary" : "primary"}
                    size="lg"
                    loading={busy}
                    disabled={!token.trim()}
                    className="w-full"
                  >
                    {busy ? "Signing in…" : "Sign in as Operator"}
                  </Button>
                </form>
              )}

              <div className="flex items-center justify-between rounded-lg border border-border bg-surface-2/60 px-3 py-2.5 text-xs text-fg-muted">
                <span className="flex items-center gap-2">
                  <Lock className="h-3.5 w-3.5 text-fg-subtle" aria-hidden />
                  Enterprise SAML / OIDC SSO
                </span>
                <Badge tone="neutral">Roadmap</Badge>
              </div>
            </div>
          </div>

          <div className="flex flex-wrap items-center justify-center gap-4 text-xs text-fg-subtle lg:hidden">
            <span>
              v{BUILD.version} · {BUILD.commit}
            </span>
            {BRAND.termsUrl && (
              <a href={BRAND.termsUrl} target="_blank" rel="noreferrer noopener" className="hover:text-fg">
                Terms
              </a>
            )}
            {BRAND.privacyUrl && (
              <a href={BRAND.privacyUrl} target="_blank" rel="noreferrer noopener" className="hover:text-fg">
                Privacy
              </a>
            )}
            {BRAND.statusUrl && (
              <a href={BRAND.statusUrl} target="_blank" rel="noreferrer noopener" className="hover:text-fg">
                Status
              </a>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
