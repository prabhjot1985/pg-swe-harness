import React, { createContext, useCallback, useContext, useRef, useState } from "react";
import { AlertTriangle, X } from "lucide-react";
import { AlertDialog, Dialog as RDialog } from "radix-ui";
import { Button, type ButtonVariant } from "./Button";
import { cn } from "./cn";
import { Input } from "./Form";

// ---------------------------------------------------------------------------
// Dialog (modal)
// ---------------------------------------------------------------------------

export function Dialog({
  open,
  onOpenChange,
  title,
  description,
  children,
  footer,
  size = "md",
}: {
  open: boolean;
  onOpenChange: (v: boolean) => void;
  title: React.ReactNode;
  description?: React.ReactNode;
  children?: React.ReactNode;
  footer?: React.ReactNode;
  size?: "sm" | "md" | "lg";
}) {
  const w = { sm: "max-w-sm", md: "max-w-lg", lg: "max-w-2xl" }[size];
  return (
    <RDialog.Root open={open} onOpenChange={onOpenChange}>
      <RDialog.Portal>
        <RDialog.Overlay className="fixed inset-0 z-50 animate-fade-in bg-overlay backdrop-blur-[2px]" />
        <RDialog.Content
          className={cn(
            "fixed top-1/2 left-1/2 z-50 w-[calc(100vw-2rem)] -translate-x-1/2 -translate-y-1/2 animate-scale-in rounded-xl border border-border bg-surface shadow-pop focus:outline-none",
            w
          )}
        >
          <div className="flex items-start justify-between gap-4 px-6 pt-5">
            <div className="min-w-0">
              <RDialog.Title className="text-base font-semibold text-fg">{title}</RDialog.Title>
              {description ? (
                <RDialog.Description className="mt-1 text-sm text-fg-muted">{description}</RDialog.Description>
              ) : (
                <RDialog.Description className="sr-only">{typeof title === "string" ? title : "Dialog"}</RDialog.Description>
              )}
            </div>
            <RDialog.Close asChild>
              <Button variant="ghost" size="sm" iconOnly icon={X} aria-label="Close" />
            </RDialog.Close>
          </div>
          {children && <div className="px-6 pt-4 pb-2">{children}</div>}
          {footer && <div className="flex flex-wrap justify-end gap-2 px-6 pt-3 pb-5">{footer}</div>}
          {!footer && <div className="pb-4" />}
        </RDialog.Content>
      </RDialog.Portal>
    </RDialog.Root>
  );
}

// ---------------------------------------------------------------------------
// Sheet (side panel) — used for dense edit forms like repo overrides
// ---------------------------------------------------------------------------

export function Sheet({
  open,
  onOpenChange,
  title,
  description,
  children,
  footer,
  width = "max-w-lg",
}: {
  open: boolean;
  onOpenChange: (v: boolean) => void;
  title: React.ReactNode;
  description?: React.ReactNode;
  children: React.ReactNode;
  footer?: React.ReactNode;
  width?: string;
}) {
  return (
    <RDialog.Root open={open} onOpenChange={onOpenChange}>
      <RDialog.Portal>
        <RDialog.Overlay className="fixed inset-0 z-50 animate-fade-in bg-overlay" />
        <RDialog.Content
          className={cn(
            "fixed inset-y-0 right-0 z-50 flex w-full animate-slide-in-right flex-col border-l border-border bg-surface shadow-pop focus:outline-none",
            width
          )}
        >
          <div className="flex items-start justify-between gap-4 border-b border-border px-6 py-4">
            <div className="min-w-0">
              <RDialog.Title className="truncate text-base font-semibold text-fg">{title}</RDialog.Title>
              <RDialog.Description className={description ? "mt-1 text-sm text-fg-muted" : "sr-only"}>
                {description ?? "Side panel"}
              </RDialog.Description>
            </div>
            <RDialog.Close asChild>
              <Button variant="ghost" size="sm" iconOnly icon={X} aria-label="Close panel" />
            </RDialog.Close>
          </div>
          <div className="flex-1 overflow-y-auto px-6 py-5">{children}</div>
          {footer && (
            <div className="flex flex-wrap items-center justify-end gap-2 border-t border-border bg-surface-2/40 px-6 py-3">
              {footer}
            </div>
          )}
        </RDialog.Content>
      </RDialog.Portal>
    </RDialog.Root>
  );
}

// ---------------------------------------------------------------------------
// Confirm dialog — promise-based `useConfirm()` for destructive actions
// ---------------------------------------------------------------------------

export interface ConfirmOptions {
  title: React.ReactNode;
  description?: React.ReactNode;
  /** Bulleted consequences shown under the description. */
  consequences?: React.ReactNode[];
  confirmLabel?: string;
  cancelLabel?: string;
  tone?: "danger" | "warning" | "default";
  /** If set, the user must type this exact text to enable the confirm button. */
  typeToConfirm?: string;
}

type Resolver = (ok: boolean) => void;
const ConfirmContext = createContext<((o: ConfirmOptions) => Promise<boolean>) | null>(null);

export function ConfirmProvider({ children }: { children: React.ReactNode }) {
  const [opts, setOpts] = useState<ConfirmOptions | null>(null);
  const [typed, setTyped] = useState("");
  const resolver = useRef<Resolver | null>(null);

  const confirm = useCallback((o: ConfirmOptions) => {
    setTyped("");
    setOpts(o);
    return new Promise<boolean>((resolve) => {
      resolver.current = resolve;
    });
  }, []);

  const close = (ok: boolean) => {
    resolver.current?.(ok);
    resolver.current = null;
    setOpts(null);
  };

  const tone = opts?.tone ?? "danger";
  const variant: ButtonVariant = tone === "danger" ? "danger" : "primary";
  const needsTyping = !!opts?.typeToConfirm;
  const typedOk = !needsTyping || typed.trim() === opts?.typeToConfirm;

  return (
    <ConfirmContext.Provider value={confirm}>
      {children}
      <AlertDialog.Root open={!!opts} onOpenChange={(v) => !v && close(false)}>
        <AlertDialog.Portal>
          <AlertDialog.Overlay className="fixed inset-0 z-[70] animate-fade-in bg-overlay backdrop-blur-[2px]" />
          <AlertDialog.Content className="fixed top-1/2 left-1/2 z-[70] w-[calc(100vw-2rem)] max-w-md -translate-x-1/2 -translate-y-1/2 animate-scale-in rounded-xl border border-border bg-surface p-6 shadow-pop focus:outline-none">
            <div className="flex items-start gap-4">
              {tone !== "default" && (
                <div
                  className={cn(
                    "flex h-10 w-10 shrink-0 items-center justify-center rounded-full",
                    tone === "danger" ? "bg-danger/10 text-danger-fg" : "bg-warning/10 text-warning-fg"
                  )}
                >
                  <AlertTriangle className="h-5 w-5" aria-hidden />
                </div>
              )}
              <div className="min-w-0 flex-1">
                <AlertDialog.Title className="text-base font-semibold text-fg">{opts?.title}</AlertDialog.Title>
                <AlertDialog.Description asChild>
                  <div className="mt-1.5 space-y-2 text-sm text-fg-muted">
                    {opts?.description && <p>{opts.description}</p>}
                    {opts?.consequences && opts.consequences.length > 0 && (
                      <ul className="list-disc space-y-1 pl-5">
                        {opts.consequences.map((c, i) => (
                          <li key={i}>{c}</li>
                        ))}
                      </ul>
                    )}
                  </div>
                </AlertDialog.Description>
                {needsTyping && (
                  <div className="mt-4 space-y-1.5">
                    <label htmlFor="confirm-type" className="block text-[13px] text-fg-muted">
                      Type <code className="rounded bg-surface-2 px-1 py-0.5 text-fg">{opts?.typeToConfirm}</code> to confirm
                    </label>
                    <Input
                      id="confirm-type"
                      autoFocus
                      autoComplete="off"
                      value={typed}
                      onChange={(e) => setTyped(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" && typedOk) close(true);
                      }}
                    />
                  </div>
                )}
              </div>
            </div>
            <div className="mt-6 flex justify-end gap-2">
              <AlertDialog.Cancel asChild>
                <Button variant="secondary" size="md">
                  {opts?.cancelLabel ?? "Cancel"}
                </Button>
              </AlertDialog.Cancel>
              <Button variant={variant} size="md" disabled={!typedOk} onClick={() => close(true)} autoFocus={!needsTyping}>
                {opts?.confirmLabel ?? "Confirm"}
              </Button>
            </div>
          </AlertDialog.Content>
        </AlertDialog.Portal>
      </AlertDialog.Root>
    </ConfirmContext.Provider>
  );
}

export function useConfirm() {
  const ctx = useContext(ConfirmContext);
  if (!ctx) throw new Error("useConfirm must be used inside ConfirmProvider");
  return ctx;
}
