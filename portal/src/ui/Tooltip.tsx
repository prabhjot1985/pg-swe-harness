import React from "react";
import { Tooltip as RTooltip } from "radix-ui";

export function TooltipProvider({ children }: { children: React.ReactNode }) {
  return (
    <RTooltip.Provider delayDuration={300} skipDelayDuration={150}>
      {children}
    </RTooltip.Provider>
  );
}

export interface TooltipProps {
  content: React.ReactNode;
  children: React.ReactElement;
  side?: "top" | "right" | "bottom" | "left";
  align?: "start" | "center" | "end";
  /** When false the trigger renders without a tooltip (handy for conditional hints). */
  enabled?: boolean;
}

export function Tooltip({ content, children, side = "top", align = "center", enabled = true }: TooltipProps) {
  if (!enabled || content == null || content === "") return children;
  return (
    <RTooltip.Root>
      <RTooltip.Trigger asChild>{children}</RTooltip.Trigger>
      <RTooltip.Portal>
        <RTooltip.Content
          side={side}
          align={align}
          sideOffset={6}
          collisionPadding={8}
          className="z-[60] max-w-xs animate-fade-in rounded-md border border-border bg-surface px-2.5 py-1.5 text-xs leading-snug text-fg shadow-pop"
        >
          {content}
        </RTooltip.Content>
      </RTooltip.Portal>
    </RTooltip.Root>
  );
}
