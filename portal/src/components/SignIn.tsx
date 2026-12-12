import React, { useState } from "react";
import { Github, KeyRound, ShieldCheck } from "lucide-react";
import { api } from "../api/client";
import { useAuth } from "../context/AuthContext";
import { ThemeSwitcher } from "./ThemeSwitcher";

export function SignIn() {
  const { me, config, reload } = useAuth();
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const oauthEnabled = me?.oauth_enabled ?? config?.oauth_enabled ?? false;
  const operatorEnabled = me?.operator_login_enabled ?? config?.operator_login_enabled ?? true;

  async function onSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      await api.loginOperator(token.trim());
      await reload();
    } catch (err: any) {
      setError(err?.message || "Failed to sign in");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="relative flex min-h-screen items-center justify-center bg-zinc-950 px-4">
      <div className="absolute top-4 right-4 w-44">
        <ThemeSwitcher placement="down" />
      </div>
      <div className="w-full max-w-md rounded-2xl border border-zinc-800 bg-zinc-900 p-8 shadow-2xl">
        <div className="flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-emerald-500/15 text-emerald-400">
            <ShieldCheck className="h-5 w-5" />
          </div>
          <div>
            <h1 className="text-lg font-semibold text-zinc-100">pg-swe-harness</h1>
            <p className="text-xs text-zinc-400">Tenant Portal & Live Run Console</p>
          </div>
        </div>

        <div className="mt-6 space-y-5">
          {oauthEnabled && (
            <a
              href="/auth/github/login"
              className="flex w-full items-center justify-center gap-2 rounded-lg bg-zinc-100 px-4 py-2.5 text-sm font-medium text-zinc-950 transition hover:opacity-90"
            >
              <Github className="h-4 w-4" />
              Sign in with GitHub
            </a>
          )}

          {oauthEnabled && operatorEnabled && (
            <div className="relative flex items-center py-1">
              <div className="flex-grow border-t border-zinc-800" />
              <span className="mx-3 text-xs uppercase tracking-wider text-zinc-500">or</span>
              <div className="flex-grow border-t border-zinc-800" />
            </div>
          )}

          {operatorEnabled && (
            <form onSubmit={onSubmit} className="space-y-3">
              <label className="block text-xs font-medium text-zinc-300">
                Local Operator Token (<code className="text-zinc-400">HARNESS_ADMIN_TOKEN</code>)
              </label>
              <div className="relative">
                <KeyRound className="pointer-events-none absolute top-2.5 left-3 h-4 w-4 text-zinc-500" />
                <input
                  type="password"
                  required
                  value={token}
                  onChange={(e) => setToken(e.target.value)}
                  placeholder="Enter admin token..."
                  className="w-full rounded-lg border border-zinc-700 bg-zinc-950 py-2 pr-3 pl-9 font-mono text-sm text-zinc-100 placeholder-zinc-600 focus:border-emerald-500 focus:outline-none"
                />
              </div>
              {error && (
                <div className="rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-300">
                  {error}
                </div>
              )}
              <button
                type="submit"
                disabled={busy || !token.trim()}
                className="w-full rounded-lg bg-emerald-600 px-4 py-2 text-sm font-medium text-white transition hover:bg-emerald-500 disabled:opacity-50"
              >
                {busy ? "Signing in..." : "Sign in as Operator"}
              </button>
            </form>
          )}
        </div>
      </div>
    </div>
  );
}
