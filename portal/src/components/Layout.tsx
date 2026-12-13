import React, { useEffect, useState } from "react";
import { NavLink, useLocation } from "react-router-dom";
import {
  Activity,
  BookOpenCheck,
  Check,
  Eye,
  GitPullRequest,
  LayoutDashboard,
  LogOut,
  Maximize2,
  Menu,
  Minimize2,
  Monitor,
  Moon,
  Palette,
  PanelLeftClose,
  PanelLeftOpen,
  Rocket,
  Search,
  Settings,
  Shield,
  Sun,
  X,
} from "lucide-react";
import { Dialog as RDialog, DropdownMenu } from "radix-ui";
import { BRAND, BUILD } from "../brand";
import { useAuth } from "../context/AuthContext";
import { useTheme } from "../context/ThemeContext";
import { fmtRelative } from "../lib/format";
import { Badge, Button, cn, Kbd, Tooltip } from "../ui";
import { BrandMark } from "./BrandMark";
import { CommandPalette } from "./CommandPalette";
import { InstallationSwitcher } from "./InstallationSwitcher";
import { SessionGuard } from "./SessionGuard";

const SIDEBAR_KEY = "agentharness.sidebar_collapsed";

function readCollapsed(): boolean {
  try {
    return localStorage.getItem(SIDEBAR_KEY) === "1";
  } catch {
    return false;
  }
}

export function Layout({ children }: { children: React.ReactNode }) {
  const { me, activeInstallation, activeRole, logout, logoutAll } = useAuth();
  const { theme, setTheme, themes, density, setDensity } = useTheme();
  const location = useLocation();
  const [collapsed, setCollapsed] = useState(readCollapsed);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [cmdOpen, setCmdOpen] = useState(false);

  useEffect(() => {
    setMobileOpen(false);
  }, [location.pathname, location.search]);

  const toggleCollapsed = () => {
    setCollapsed((prev) => {
      const next = !prev;
      try {
        localStorage.setItem(SIDEBAR_KEY, next ? "1" : "0");
      } catch {
        // ignore
      }
      return next;
    });
  };

  const navItems = [
    { to: "/", label: "Dashboard", icon: LayoutDashboard, badge: null as number | null },
    {
      to: "/tasks",
      label: "Live Runs",
      icon: Activity,
      badge: activeInstallation?.active_sandboxes ? activeInstallation.active_sandboxes : null,
    },
    { to: "/reviews", label: "PR Reviews", icon: GitPullRequest, badge: null },
    { to: "/shadow", label: "Shadow Reviews", icon: Eye, badge: null },
    { to: "/wiki", label: "Wiki Governance", icon: BookOpenCheck, badge: null },
    { to: "/onboarding", label: "Setup Wizard", icon: Rocket, badge: null },
    { to: "/settings", label: "Settings", icon: Settings, badge: null },
  ];

  const user = me?.user;
  const initials = (user?.login ?? "U").slice(0, 2).toUpperCase();
  const primaryThemes = themes.filter((t) => t.group === "primary");
  const extraThemes = themes.filter((t) => t.group === "palette");

  const renderSidebarBody = (isCollapsed: boolean) => (
    <div className="flex h-full flex-col">
      <div
        className={cn(
          "flex h-14 items-center border-b border-border px-3",
          isCollapsed ? "justify-center" : "justify-between px-4"
        )}
      >
        <BrandMark collapsed={isCollapsed} />
        {!isCollapsed && (
          <Button
            variant="ghost"
            size="xs"
            iconOnly
            icon={PanelLeftClose}
            aria-label="Collapse sidebar"
            onClick={toggleCollapsed}
            className="hidden lg:inline-flex"
          />
        )}
      </div>

      <div className={cn("border-b border-border", isCollapsed ? "p-2" : "p-3")}>
        <InstallationSwitcher collapsed={isCollapsed} />
      </div>

      <nav aria-label="Primary" className="flex-1 space-y-1 overflow-y-auto p-2.5">
        {navItems.map(({ to, label, icon: Icon, badge }) => {
          const link = (
            <NavLink
              key={to}
              to={to}
              end={to === "/"}
              className={({ isActive }) =>
                cn(
                  "flex items-center rounded-lg text-[13px] font-medium transition-colors",
                  isCollapsed ? "justify-center px-2 py-2.5" : "justify-between px-3 py-2",
                  isActive
                    ? "bg-accent/10 text-accent-fg"
                    : "text-fg-muted hover:bg-surface-2 hover:text-fg"
                )
              }
            >
              <span className="flex items-center gap-2.5">
                <Icon className="h-4 w-4 shrink-0" aria-hidden />
                {!isCollapsed && <span>{label}</span>}
              </span>
              {!isCollapsed && badge != null && (
                <span className="rounded-full bg-info/15 px-2 py-0.5 font-mono text-[11px] font-medium text-info-fg tabular">
                  {badge}
                </span>
              )}
            </NavLink>
          );
          return isCollapsed ? (
            <Tooltip key={to} content={label} side="right">
              {link}
            </Tooltip>
          ) : (
            link
          );
        })}
      </nav>

      <div className="border-t border-border p-3">
        {isCollapsed ? (
          <div className="flex justify-center">
            <Button
              variant="ghost"
              size="sm"
              iconOnly
              icon={PanelLeftOpen}
              aria-label="Expand sidebar"
              onClick={toggleCollapsed}
            />
          </div>
        ) : (
          <div className="flex items-center justify-between text-xs text-fg-subtle">
            <span>{BRAND.name}</span>
            <span className="font-mono">
              v{BUILD.version} · {BUILD.commit}
            </span>
          </div>
        )}
      </div>
    </div>
  );

  return (
    <div className="flex min-h-screen bg-canvas text-fg">
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-[90] focus:rounded-lg focus:bg-accent focus:px-3 focus:py-2 focus:text-sm focus:font-medium focus:text-on-accent"
      >
        Skip to content
      </a>

      {/* Desktop Sidebar */}
      <aside
        className={cn(
          "hidden shrink-0 flex-col border-r border-border bg-surface transition-[width] duration-150 lg:flex",
          collapsed ? "w-16" : "w-64"
        )}
      >
        {renderSidebarBody(collapsed)}
      </aside>

      {/* Mobile Drawer */}
      <RDialog.Root open={mobileOpen} onOpenChange={setMobileOpen}>
        <RDialog.Portal>
          <RDialog.Overlay className="fixed inset-0 z-50 animate-fade-in bg-overlay lg:hidden" />
          <RDialog.Content className="fixed inset-y-0 left-0 z-50 w-72 border-r border-border bg-surface shadow-pop focus:outline-none lg:hidden">
            <RDialog.Title className="sr-only">Navigation</RDialog.Title>
            <RDialog.Description className="sr-only">Portal navigation menu</RDialog.Description>
            <div className="absolute top-3 right-3 z-10">
              <Button
                variant="ghost"
                size="sm"
                iconOnly
                icon={X}
                aria-label="Close navigation"
                onClick={() => setMobileOpen(false)}
              />
            </div>
            {renderSidebarBody(false)}
          </RDialog.Content>
        </RDialog.Portal>
      </RDialog.Root>

      {/* Main Column */}
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-30 flex h-14 items-center justify-between gap-3 border-b border-border bg-surface/90 px-4 backdrop-blur supports-[backdrop-filter]:bg-surface/80 sm:px-6">
          <div className="flex items-center gap-2">
            <Button
              variant="ghost"
              size="sm"
              iconOnly
              icon={Menu}
              aria-label="Open navigation menu"
              onClick={() => setMobileOpen(true)}
              className="lg:hidden"
            />
            <button
              type="button"
              onClick={() => setCmdOpen(true)}
              className="flex h-8 items-center gap-2 rounded-lg border border-border bg-surface-2/70 px-3 text-xs text-fg-muted transition-colors hover:border-border-strong hover:text-fg sm:w-64 sm:justify-between"
            >
              <span className="flex items-center gap-2">
                <Search className="h-3.5 w-3.5 text-fg-subtle" aria-hidden />
                <span className="hidden sm:inline">Search or jump…</span>
                <span className="sm:hidden">Jump</span>
              </span>
              <Kbd className="hidden sm:inline-flex">⌘K</Kbd>
            </button>
          </div>

          <div className="flex items-center gap-2.5">
            {activeInstallation && (
              <div className="hidden items-center gap-2 md:flex">
                <Badge tone="neutral" icon={Shield}>
                  {user?.is_operator ? "Operator" : activeRole}
                </Badge>
              </div>
            )}

            <DropdownMenu.Root>
              <DropdownMenu.Trigger asChild>
                <button
                  type="button"
                  aria-label="User menu and preferences"
                  className="flex items-center gap-2 rounded-lg border border-border bg-surface px-2 py-1 text-left transition-colors hover:border-border-strong hover:bg-surface-2"
                >
                  {user?.avatar_url ? (
                    <img
                      src={user.avatar_url}
                      alt={user.login}
                      className="h-6 w-6 rounded-full object-cover"
                    />
                  ) : (
                    <span className="flex h-6 w-6 items-center justify-center rounded-full bg-accent/15 font-mono text-[11px] font-semibold text-accent-fg">
                      {initials}
                    </span>
                  )}
                  <span className="hidden max-w-32 truncate text-[13px] font-medium text-fg sm:inline">
                    {user?.login ?? "unknown"}
                  </span>
                </button>
              </DropdownMenu.Trigger>

              <DropdownMenu.Portal>
                <DropdownMenu.Content
                  align="end"
                  sideOffset={6}
                  className="z-50 w-64 animate-scale-in rounded-xl border border-border bg-surface p-1.5 shadow-pop"
                >
                  <div className="border-b border-border px-2.5 py-2">
                    <div className="truncate text-sm font-medium text-fg">
                      {user?.login ?? "unknown"}
                    </div>
                    <div className="mt-0.5 flex items-center justify-between text-xs text-fg-subtle">
                      <span>{user?.is_operator ? "Operator" : `Role: ${activeRole}`}</span>
                      {user?.session_expires_at && (
                        <span>Expires {fmtRelative(user.session_expires_at)}</span>
                      )}
                    </div>
                  </div>

                  <div className="px-2.5 pt-2 pb-1 text-[11px] font-semibold uppercase tracking-wider text-fg-subtle">
                    Appearance
                  </div>
                  {primaryThemes.map((t) => {
                    const Icon = t.id === "light" ? Sun : t.id === "dark" ? Moon : Monitor;
                    return (
                      <DropdownMenu.Item
                        key={t.id}
                        onSelect={() => setTheme(t.id)}
                        className="flex cursor-pointer items-center justify-between rounded-lg px-2.5 py-1.5 text-[13px] text-fg outline-none data-[highlighted]:bg-surface-2"
                      >
                        <span className="flex items-center gap-2">
                          <Icon className="h-3.5 w-3.5 text-fg-subtle" />
                          {t.label}
                        </span>
                        {theme === t.id && <Check className="h-3.5 w-3.5 text-accent-fg" />}
                      </DropdownMenu.Item>
                    );
                  })}

                  <DropdownMenu.Sub>
                    <DropdownMenu.SubTrigger className="flex cursor-pointer items-center justify-between rounded-lg px-2.5 py-1.5 text-[13px] text-fg outline-none data-[highlighted]:bg-surface-2">
                      <span className="flex items-center gap-2">
                        <Palette className="h-3.5 w-3.5 text-fg-subtle" />
                        More palettes
                      </span>
                      <span className="text-xs text-fg-subtle">▸</span>
                    </DropdownMenu.SubTrigger>
                    <DropdownMenu.Portal>
                      <DropdownMenu.SubContent
                        sideOffset={6}
                        className="z-50 w-48 rounded-xl border border-border bg-surface p-1.5 shadow-pop"
                      >
                        {extraThemes.map((t) => (
                          <DropdownMenu.Item
                            key={t.id}
                            onSelect={() => setTheme(t.id)}
                            className="flex cursor-pointer items-center justify-between rounded-lg px-2.5 py-1.5 text-[13px] text-fg outline-none data-[highlighted]:bg-surface-2"
                          >
                            <span className="flex items-center gap-2">
                              <span
                                className="h-3 w-3 rounded-full border border-border-strong"
                                style={{ backgroundColor: t.swatches[2] }}
                              />
                              {t.label}
                            </span>
                            {theme === t.id && <Check className="h-3.5 w-3.5 text-accent-fg" />}
                          </DropdownMenu.Item>
                        ))}
                      </DropdownMenu.SubContent>
                    </DropdownMenu.Portal>
                  </DropdownMenu.Sub>

                  <DropdownMenu.Item
                    onSelect={() => setDensity(density === "compact" ? "comfortable" : "compact")}
                    className="flex cursor-pointer items-center justify-between rounded-lg px-2.5 py-1.5 text-[13px] text-fg outline-none data-[highlighted]:bg-surface-2"
                  >
                    <span className="flex items-center gap-2">
                      {density === "compact" ? (
                        <Maximize2 className="h-3.5 w-3.5 text-fg-subtle" />
                      ) : (
                        <Minimize2 className="h-3.5 w-3.5 text-fg-subtle" />
                      )}
                      Table density
                    </span>
                    <span className="text-xs text-fg-subtle capitalize">{density}</span>
                  </DropdownMenu.Item>

                  <DropdownMenu.Separator className="my-1.5 h-px bg-border" />

                  <DropdownMenu.Item
                    onSelect={() => void logout()}
                    className="flex cursor-pointer items-center gap-2 rounded-lg px-2.5 py-1.5 text-[13px] text-fg outline-none data-[highlighted]:bg-surface-2"
                  >
                    <LogOut className="h-3.5 w-3.5 text-fg-subtle" />
                    Sign out
                  </DropdownMenu.Item>

                  <DropdownMenu.Item
                    onSelect={() => void logoutAll()}
                    className="flex cursor-pointer items-center gap-2 rounded-lg px-2.5 py-1.5 text-[13px] text-danger-fg outline-none data-[highlighted]:bg-danger/10"
                  >
                    <LogOut className="h-3.5 w-3.5" />
                    Sign out all sessions
                  </DropdownMenu.Item>
                </DropdownMenu.Content>
              </DropdownMenu.Portal>
            </DropdownMenu.Root>
          </div>
        </header>

        <main id="main-content" className="min-w-0 flex-1 overflow-y-auto">
          <div className="mx-auto max-w-7xl px-4 py-6 sm:px-6">{children}</div>
        </main>
      </div>

      <CommandPalette open={cmdOpen} onOpenChange={setCmdOpen} />
      <SessionGuard />
    </div>
  );
}
