import React from "react";
import { AlertCircle, AlertTriangle, CheckCircle2, Info, X } from "lucide-react";
import { cn } from "./cn";

export type Tone = "info" | "success" | "warning" | "danger" | "neutral";

const TONE: Record<Tone, { box: string; icon: React.ComponentType<{ className?: string }>; iconCls: string }> = {
  info: { box: "border-info/30 bg-info/8 text-fg", icon: Info, iconCls: "text-info-fg" },
  success: { box: "border-success/30 bg-success/8 text-fg", icon: CheckCircle2, iconCls: "text-success-fg" },
  warning: { box: "border-warning/35 bg-warning/8 text-fg", icon: AlertTriangle, iconCls: "text-warning-fg" },
  danger: { box: "border-danger/35 bg-danger/8 text-fg", icon: AlertCircle, iconCls: "text-danger-fg" },
  neutral: { box: "border-border bg-surface-2 text-fg", icon: Info, iconCls: "text-fg-muted" },
};

export function Banner({
  tone = "info",
  title,
  children,
  actions,
  onDismiss,
  className,
  icon,
}: {
  tone?: Tone;
  title?: React.ReactNode;
  children?: React.ReactNode;
  actions?: React.ReactNode;
  onDismiss?: () => void;
  className?: string;
  icon?: React.ComponentType<{ className?: string }>;
}) {
  const t = TONE[tone];
  const Icon = icon ?? t.icon;
  return (
    <div
      role={tone === "danger" ? "alert" : "status"}
      className={cn("flex items-start gap-3 rounded-xl border px-4 py-3", t.box, className)}
    >
      <Icon className={cn("mt-0.5 h-4.5 w-4.5 shrink-0", t.iconCls)} aria-hidden />
      <div className="min-w-0 flex-1 text-sm">
        {title && <div className="font-medium text-fg">{title}</div>}
        {children && <div className={cn("text-fg-muted", Boolean(title) && "mt-0.5")}>{children}</div>}
        {actions && <div className="mt-2.5 flex flex-wrap gap-2">{actions}</div>}
      </div>
      {onDismiss && (
        <button
          type="button"
          onClick={onDismiss}
          className="rounded p-1 text-fg-subtle hover:bg-surface-2 hover:text-fg"
          aria-label="Dismiss"
        >
          <X className="h-4 w-4" />
        </button>
      )}
    </div>
  );
}
