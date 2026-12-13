import React from "react";
import { NavLink } from "react-router-dom";
import {
  Activity,
  BookOpenCheck,
  ExternalLink,
  Eye,
  GitPullRequest,
  LayoutDashboard,
  LogOut,
  RefreshCw,
  Settings2,
  ShieldCheck,
} from "lucide-react";
import { useAuth } from "../context/AuthContext";
import { StatusBadge } from "./StatusBadge";
import { ThemeSwitcher } from "./ThemeSwitcher";

export function Layout({ children }: { children: React.ReactNode }) {
  const { me, installations, selectedId, setSelectedId, refreshInstallations, logout } =
    useAuth();
  const active = installations.find((i) => i.id === selectedId) ?? null;

  const navItems = [
    { to: "/", label: "Dashboard", icon: LayoutDashboard, badge: null },
    {
      to: "/tasks",
      label: "Live Runs",
      icon: Activity,
      badge: active?.active_sandboxes ? active.active_sandboxes : null,
    },
    { to: "/onboarding", label: "Onboarding & Settings", icon: Settings2, badge: null },
    { to: "/reviews", label: "PR Reviews", icon: GitPullRequest, badge: null },
    { to: "/shadow", label: "Shadow Reviews", icon: Eye, badge: null },
    { to: "/wiki", label: "Wiki Governance", icon: BookOpenCheck, badge: null },
  ];

  return (
    <div className="flex min-h-screen bg-zinc-950 text-zinc-100">
      <aside className="flex w-64 shrink-0 flex-col border-r border-zinc-800 bg-zinc-900/70">
        <div className="flex items-center justify-between border-b border-zinc-800 px-4 py-4">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-emerald-500/15 text-emerald-400">
              <ShieldCheck className="h-4 w-4" />
            </div>
            <div>
              <div className="text-sm font-semibold leading-none text-zinc-100">pg-swe-harness</div>
              <div className="mt-1 text-[11px] text-zinc-400">Tenant Portal</div>
            </div>
          </div>
          {active?.review_mode && <StatusBadge status={active.review_mode} />}
        </div>

        <div className="border-b border-zinc-800 p-4">
          <div className="flex items-center justify-between text-[11px] font-medium uppercase tracking-wider text-zinc-400">
            <span>Installation</span>
            {me?.user?.auth_kind === "github" && (
              <button
                onClick={() => void refreshInstallations()}
                className="text-zinc-400 hover:text-zinc-200"
                title="Refresh GitHub installations"
              >
                <RefreshCw className="h-3 w-3" />
              </button>
            )}
          </div>
          <select
            value={selectedId ?? ""}
            onChange={(e) => setSelectedId(e.target.value ? Number(e.target.value) : null)}
            className="mt-2 w-full rounded-lg border border-zinc-700 bg-zinc-950 px-2.5 py-1.5 text-xs font-medium text-zinc-100 focus:border-emerald-500 focus:outline-none"
          >
            {installations.length === 0 ? (
              <option value="">No installations yet</option>
            ) : (
              installations.map((i) => (
                <option key={i.id} value={i.id}>
                  {i.account_login} (#{i.id})
                </option>
              ))
            )}
          </select>
          {me?.install_url && (
            <a
              href={me.install_url}
              target="_blank"
              rel="noreferrer"
              className="mt-2 flex items-center justify-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-800/50 px-2.5 py-1.5 text-xs font-medium text-zinc-200 transition hover:bg-zinc-800"
            >
              Install GitHub App
              <ExternalLink className="h-3 w-3" />
            </a>
          )}
        </div>

        <nav className="flex-1 space-y-1 p-3">
          {navItems.map(({ to, label, icon: Icon, badge }) => (
            <NavLink
              key={to}
              to={to}
              end={to === "/"}
              className={({ isActive }) =>
                `flex items-center justify-between rounded-lg px-3 py-2 text-xs font-medium transition ${
                  isActive
                    ? "bg-zinc-800 text-zinc-100"
                    : "text-zinc-400 hover:bg-zinc-800/50 hover:text-zinc-200"
                }`
              }
            >
              <span className="flex items-center gap-2.5">
                <Icon className="h-4 w-4" />
                {label}
              </span>
              {badge != null && (
                <span className="rounded-full bg-sky-500/20 px-2 py-0.5 font-mono text-[11px] text-sky-300">
                  {badge}
                </span>
              )}
            </NavLink>
          ))}
        </nav>

        <div className="space-y-3 border-t border-zinc-800 p-4">
          <ThemeSwitcher placement="up" />
          <div className="flex items-center justify-between gap-2">
            <div className="min-w-0">
              <div className="truncate text-xs font-medium text-zinc-200">
                {me?.user?.login ?? "unknown"}
              </div>
              <div className="text-[11px] text-zinc-500">
                {me?.user?.is_operator ? "Operator" : "GitHub Admin"}
              </div>
            </div>
            <button
              onClick={() => void logout()}
              className="rounded-lg p-1.5 text-zinc-400 transition hover:bg-zinc-800 hover:text-zinc-100"
              title="Sign out"
            >
              <LogOut className="h-4 w-4" />
            </button>
          </div>
        </div>
      </aside>

      <main className="min-w-0 flex-1 overflow-y-auto">
        <div className="mx-auto max-w-7xl px-6 py-6">{children}</div>
      </main>
    </div>
  );
}
