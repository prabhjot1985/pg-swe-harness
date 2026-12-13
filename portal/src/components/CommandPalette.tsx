import { useEffect, useState } from "react";
import { Command } from "cmdk";
import {
  Activity,
  BookOpenCheck,
  Building2,
  Eye,
  GitPullRequest,
  Hash,
  LayoutDashboard,
  Maximize2,
  Minimize2,
  Monitor,
  Moon,
  Rocket,
  Search,
  Settings,
  Sun,
} from "lucide-react";
import { Dialog as RDialog } from "radix-ui";
import { useNavigate } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { useTheme } from "../context/ThemeContext";
import { Kbd } from "../ui";

export function CommandPalette({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (v: boolean) => void;
}) {
  const navigate = useNavigate();
  const { installations, selectedId, setSelectedId } = useAuth();
  const { setTheme, density, setDensity } = useTheme();
  const [search, setSearch] = useState("");

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        onOpenChange(!open);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onOpenChange]);

  const go = (to: string) => {
    onOpenChange(false);
    setSearch("");
    navigate(to);
  };

  const taskIdMatch = search.trim().replace(/^#/, "");
  const isTaskId = /^\d+$/.test(taskIdMatch);

  const itemCls =
    "flex cursor-pointer items-center justify-between gap-2 rounded-lg px-3 py-2 text-sm text-fg aria-selected:bg-surface-2";

  return (
    <RDialog.Root
      open={open}
      onOpenChange={(v) => {
        onOpenChange(v);
        if (!v) setSearch("");
      }}
    >
      <RDialog.Portal>
        <RDialog.Overlay className="fixed inset-0 z-[75] animate-fade-in bg-overlay backdrop-blur-[2px]" />
        <RDialog.Content className="fixed top-[18%] left-1/2 z-[75] w-[calc(100vw-2rem)] max-w-xl -translate-x-1/2 animate-scale-in overflow-hidden rounded-xl border border-border bg-surface shadow-pop focus:outline-none">
          <RDialog.Title className="sr-only">Command palette</RDialog.Title>
          <RDialog.Description className="sr-only">
            Navigate to pages, switch organizations, or jump to a task ID.
          </RDialog.Description>
          <Command label="Command palette" loop>
            <div className="flex items-center gap-2 border-b border-border px-3.5">
              <Search className="h-4 w-4 shrink-0 text-fg-subtle" aria-hidden />
              <Command.Input
                value={search}
                onValueChange={setSearch}
                placeholder="Jump to a page, organization, or #task-id…"
                className="h-11 w-full bg-transparent text-sm text-fg placeholder:text-fg-subtle focus:outline-none"
              />
              <Kbd>Esc</Kbd>
            </div>
            <Command.List className="max-h-80 overflow-y-auto p-2">
              <Command.Empty className="px-3 py-6 text-center text-sm text-fg-subtle">
                No matching commands.
              </Command.Empty>

              {isTaskId && (
                <Command.Group
                  heading="Direct lookup"
                  className="[&_[cmdk-group-heading]]:px-2 [&_[cmdk-group-heading]]:py-1.5 [&_[cmdk-group-heading]]:text-xs [&_[cmdk-group-heading]]:font-medium [&_[cmdk-group-heading]]:text-fg-subtle"
                >
                  <Command.Item
                    value={`jump task ${taskIdMatch}`}
                    onSelect={() => go(`/tasks/${taskIdMatch}`)}
                    className={itemCls}
                  >
                    <span className="flex items-center gap-2.5">
                      <Hash className="h-4 w-4 text-accent-fg" />
                      Open task <span className="font-mono font-medium">#{taskIdMatch}</span>
                    </span>
                    <Kbd>↵</Kbd>
                  </Command.Item>
                </Command.Group>
              )}

              <Command.Group
                heading="Navigation"
                className="[&_[cmdk-group-heading]]:px-2 [&_[cmdk-group-heading]]:py-1.5 [&_[cmdk-group-heading]]:text-xs [&_[cmdk-group-heading]]:font-medium [&_[cmdk-group-heading]]:text-fg-subtle"
              >
                <Command.Item value="Dashboard overview spend" onSelect={() => go("/")} className={itemCls}>
                  <span className="flex items-center gap-2.5">
                    <LayoutDashboard className="h-4 w-4 text-fg-subtle" />
                    Dashboard
                  </span>
                </Command.Item>
                <Command.Item value="Live Runs tasks sandboxes" onSelect={() => go("/tasks")} className={itemCls}>
                  <span className="flex items-center gap-2.5">
                    <Activity className="h-4 w-4 text-fg-subtle" />
                    Live Runs & Tasks
                  </span>
                </Command.Item>
                <Command.Item value="PR Reviews pull requests" onSelect={() => go("/reviews")} className={itemCls}>
                  <span className="flex items-center gap-2.5">
                    <GitPullRequest className="h-4 w-4 text-fg-subtle" />
                    PR Reviews
                  </span>
                </Command.Item>
                <Command.Item value="Shadow Reviews readiness labels" onSelect={() => go("/shadow")} className={itemCls}>
                  <span className="flex items-center gap-2.5">
                    <Eye className="h-4 w-4 text-fg-subtle" />
                    Shadow Reviews
                  </span>
                </Command.Item>
                <Command.Item value="Wiki Governance team rules" onSelect={() => go("/wiki")} className={itemCls}>
                  <span className="flex items-center gap-2.5">
                    <BookOpenCheck className="h-4 w-4 text-fg-subtle" />
                    Wiki Governance
                  </span>
                </Command.Item>
                <Command.Item value="Setup Wizard onboarding" onSelect={() => go("/onboarding")} className={itemCls}>
                  <span className="flex items-center gap-2.5">
                    <Rocket className="h-4 w-4 text-fg-subtle" />
                    Setup Wizard
                  </span>
                </Command.Item>
                <Command.Item value="Settings models repositories keys members audit" onSelect={() => go("/settings")} className={itemCls}>
                  <span className="flex items-center gap-2.5">
                    <Settings className="h-4 w-4 text-fg-subtle" />
                    Settings
                  </span>
                </Command.Item>
                <Command.Item value="Settings Audit Log" onSelect={() => go("/settings?tab=audit")} className={itemCls}>
                  <span className="flex items-center gap-2.5">
                    <Settings className="h-4 w-4 text-fg-subtle" />
                    Settings → Audit Log
                  </span>
                </Command.Item>
                <Command.Item value="Settings Members RBAC" onSelect={() => go("/settings?tab=members")} className={itemCls}>
                  <span className="flex items-center gap-2.5">
                    <Settings className="h-4 w-4 text-fg-subtle" />
                    Settings → Members & Roles
                  </span>
                </Command.Item>
              </Command.Group>

              {installations.length > 1 && (
                <Command.Group
                  heading="Switch installation"
                  className="[&_[cmdk-group-heading]]:px-2 [&_[cmdk-group-heading]]:py-1.5 [&_[cmdk-group-heading]]:text-xs [&_[cmdk-group-heading]]:font-medium [&_[cmdk-group-heading]]:text-fg-subtle"
                >
                  {installations.map((inst) => (
                    <Command.Item
                      key={inst.id}
                      value={`switch org ${inst.account_login} ${inst.id}`}
                      onSelect={() => {
                        setSelectedId(inst.id);
                        onOpenChange(false);
                      }}
                      className={itemCls}
                    >
                      <span className="flex items-center gap-2.5">
                        <Building2 className="h-4 w-4 text-fg-subtle" />
                        {inst.account_login}
                        <span className="font-mono text-xs text-fg-subtle">#{inst.id}</span>
                      </span>
                      {inst.id === selectedId && (
                        <span className="text-xs font-medium text-accent-fg">Active</span>
                      )}
                    </Command.Item>
                  ))}
                </Command.Group>
              )}

              <Command.Group
                heading="Preferences"
                className="[&_[cmdk-group-heading]]:px-2 [&_[cmdk-group-heading]]:py-1.5 [&_[cmdk-group-heading]]:text-xs [&_[cmdk-group-heading]]:font-medium [&_[cmdk-group-heading]]:text-fg-subtle"
              >
                <Command.Item
                  value="Theme System"
                  onSelect={() => {
                    setTheme("system");
                    onOpenChange(false);
                  }}
                  className={itemCls}
                >
                  <span className="flex items-center gap-2.5">
                    <Monitor className="h-4 w-4 text-fg-subtle" />
                    Theme: System
                  </span>
                </Command.Item>
                <Command.Item
                  value="Theme Light"
                  onSelect={() => {
                    setTheme("light");
                    onOpenChange(false);
                  }}
                  className={itemCls}
                >
                  <span className="flex items-center gap-2.5">
                    <Sun className="h-4 w-4 text-fg-subtle" />
                    Theme: Light
                  </span>
                </Command.Item>
                <Command.Item
                  value="Theme Dark"
                  onSelect={() => {
                    setTheme("dark");
                    onOpenChange(false);
                  }}
                  className={itemCls}
                >
                  <span className="flex items-center gap-2.5">
                    <Moon className="h-4 w-4 text-fg-subtle" />
                    Theme: Dark
                  </span>
                </Command.Item>
                <Command.Item
                  value="Toggle table density compact comfortable"
                  onSelect={() => {
                    setDensity(density === "compact" ? "comfortable" : "compact");
                    onOpenChange(false);
                  }}
                  className={itemCls}
                >
                  <span className="flex items-center gap-2.5">
                    {density === "compact" ? (
                      <Maximize2 className="h-4 w-4 text-fg-subtle" />
                    ) : (
                      <Minimize2 className="h-4 w-4 text-fg-subtle" />
                    )}
                    Density: switch to {density === "compact" ? "Comfortable" : "Compact"}
                  </span>
                </Command.Item>
              </Command.Group>
            </Command.List>
          </Command>
        </RDialog.Content>
      </RDialog.Portal>
    </RDialog.Root>
  );
}
