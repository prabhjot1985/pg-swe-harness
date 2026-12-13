import { useMemo, useState } from "react";
import { Building2, Check, ChevronsUpDown, ExternalLink, Plus, RefreshCw, User } from "lucide-react";
import { Popover } from "radix-ui";
import { toast } from "sonner";
import { fmtUsd, toNumber } from "../api/client";
import { useAuth } from "../context/AuthContext";
import { Badge, cn, getErrorMessage, SearchInput, StatusBadge, Tooltip } from "../ui";

export function InstallationSwitcher({ collapsed = false }: { collapsed?: boolean }) {
  const { me, installations, selectedId, activeInstallation, setSelectedId, refreshInstallations } =
    useAuth();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [refreshing, setRefreshing] = useState(false);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return installations;
    return installations.filter(
      (i) => i.account_login.toLowerCase().includes(q) || String(i.id).includes(q)
    );
  }, [installations, query]);

  async function onRefresh() {
    setRefreshing(true);
    try {
      await refreshInstallations();
      toast.success("Synced GitHub installations");
    } catch (err) {
      toast.error(getErrorMessage(err, "Failed to sync installations"));
    } finally {
      setRefreshing(false);
    }
  }

  const label = activeInstallation?.account_login ?? "Select organization";
  const initials = (activeInstallation?.account_login ?? "AH").slice(0, 2).toUpperCase();

  const trigger = (
    <Popover.Trigger asChild>
      <button
        type="button"
        aria-label="Switch organization installation"
        className={cn(
          "flex w-full items-center gap-2.5 rounded-lg border border-border bg-surface text-left transition-colors hover:border-border-strong hover:bg-surface-2",
          collapsed ? "justify-center p-2" : "px-2.5 py-2"
        )}
      >
        <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md bg-accent/15 font-mono text-xs font-semibold text-accent-fg">
          {initials}
        </span>
        {!collapsed && (
          <>
            <div className="min-w-0 flex-1">
              <div className="truncate text-[13px] font-medium text-fg">{label}</div>
              <div className="mt-0.5 flex items-center gap-1.5 text-xs text-fg-subtle">
                {activeInstallation ? (
                  <>
                    <span className="font-mono">#{activeInstallation.id}</span>
                    {activeInstallation.review_mode && (
                      <StatusBadge status={activeInstallation.review_mode} showRawInTooltip={false} />
                    )}
                  </>
                ) : (
                  <span>No installations</span>
                )}
              </div>
            </div>
            <ChevronsUpDown className="h-4 w-4 shrink-0 text-fg-subtle" aria-hidden />
          </>
        )}
      </button>
    </Popover.Trigger>
  );

  return (
    <Popover.Root
      open={open}
      onOpenChange={(v) => {
        setOpen(v);
        if (!v) setQuery("");
      }}
    >
      {collapsed ? <Tooltip content={label} side="right">{trigger}</Tooltip> : trigger}
      <Popover.Portal>
        <Popover.Content
          side={collapsed ? "right" : "bottom"}
          align="start"
          sideOffset={6}
          className="z-50 w-76 animate-scale-in rounded-xl border border-border bg-surface p-2 shadow-pop"
        >
          <div className="mb-2 flex items-center justify-between px-1">
            <span className="text-xs font-semibold uppercase tracking-wider text-fg-subtle">
              Installations ({installations.length})
            </span>
            {me?.user?.auth_kind === "github" && (
              <button
                type="button"
                onClick={() => void onRefresh()}
                disabled={refreshing}
                aria-label="Sync GitHub installations"
                className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-xs text-fg-muted hover:bg-surface-2 hover:text-fg disabled:opacity-50"
              >
                <RefreshCw className={cn("h-3 w-3", refreshing && "animate-spin")} aria-hidden />
                Sync
              </button>
            )}
          </div>

          {installations.length > 4 && (
            <div className="mb-2">
              <SearchInput
                value={query}
                onChange={setQuery}
                placeholder="Find organization…"
                className="w-full"
              />
            </div>
          )}

          <div className="max-h-64 space-y-1 overflow-y-auto">
            {filtered.length === 0 ? (
              <div className="px-3 py-5 text-center text-xs text-fg-subtle">
                {installations.length === 0 ? "No installations connected yet." : "No matches."}
              </div>
            ) : (
              filtered.map((inst) => {
                const selected = inst.id === selectedId;
                const spend = toNumber(inst.spend_usd);
                const ceil = Math.max(0.01, toNumber(inst.ceiling_usd ?? 1));
                const pct = Math.min(100, (spend / ceil) * 100);
                const barCls =
                  pct >= 95 ? "bg-danger" : pct >= 75 ? "bg-warning" : "bg-success";
                return (
                  <button
                    key={inst.id}
                    type="button"
                    onClick={() => {
                      setSelectedId(inst.id);
                      setOpen(false);
                    }}
                    className={cn(
                      "flex w-full flex-col gap-1.5 rounded-lg px-2.5 py-2 text-left transition-colors",
                      selected ? "bg-accent/10 text-fg" : "hover:bg-surface-2"
                    )}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="flex min-w-0 items-center gap-2">
                        {inst.account_type === "Organization" ? (
                          <Building2 className="h-3.5 w-3.5 shrink-0 text-fg-subtle" aria-hidden />
                        ) : (
                          <User className="h-3.5 w-3.5 shrink-0 text-fg-subtle" aria-hidden />
                        )}
                        <span className="truncate text-[13px] font-medium text-fg">
                          {inst.account_login}
                        </span>
                      </span>
                      <span className="flex shrink-0 items-center gap-1.5">
                        {inst.role && inst.role !== "admin" && (
                          <Badge tone="neutral">{inst.role}</Badge>
                        )}
                        {inst.review_mode && (
                          <StatusBadge status={inst.review_mode} showRawInTooltip={false} />
                        )}
                        {selected && <Check className="h-3.5 w-3.5 text-accent-fg" aria-hidden />}
                      </span>
                    </div>
                    {inst.ceiling_usd != null && (
                      <div className="flex items-center gap-2 pl-5.5">
                        <div className="h-1 flex-1 overflow-hidden rounded-full bg-surface-3">
                          <div className={cn("h-full", barCls)} style={{ width: `${pct}%` }} />
                        </div>
                        <span className="font-mono text-[11px] text-fg-subtle tabular">
                          {fmtUsd(spend)} / {fmtUsd(ceil, 0)}
                        </span>
                      </div>
                    )}
                  </button>
                );
              })
            )}
          </div>

          {me?.install_url && (
            <div className="mt-2 border-t border-border pt-2">
              <a
                href={me.install_url}
                target="_blank"
                rel="noreferrer noopener"
                className="flex items-center justify-between rounded-lg px-2.5 py-2 text-[13px] font-medium text-accent-fg hover:bg-surface-2"
              >
                <span className="flex items-center gap-2">
                  <Plus className="h-3.5 w-3.5" aria-hidden />
                  Install GitHub App
                </span>
                <ExternalLink className="h-3.5 w-3.5" aria-hidden />
              </a>
            </div>
          )}
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  );
}
