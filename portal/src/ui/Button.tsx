import React from "react";
import { Loader2 } from "lucide-react";
import { Link, type LinkProps } from "react-router-dom";
import { cn } from "./cn";
import { Tooltip } from "./Tooltip";

export type ButtonVariant = "primary" | "secondary" | "danger" | "danger-soft" | "ghost" | "link";
export type ButtonSize = "xs" | "sm" | "md" | "lg";

const VARIANTS: Record<ButtonVariant, string> = {
  primary:
    "bg-accent text-on-accent shadow-sm hover:bg-accent-hover disabled:hover:bg-accent border border-transparent",
  secondary:
    "border border-border-strong bg-surface text-fg shadow-sm hover:bg-surface-2 disabled:hover:bg-surface",
  danger:
    "border border-transparent bg-danger text-white shadow-sm hover:bg-danger-hover disabled:hover:bg-danger",
  "danger-soft":
    "border border-danger/30 bg-danger/10 text-danger-fg hover:bg-danger/15 disabled:hover:bg-danger/10",
  ghost: "border border-transparent text-fg-muted hover:bg-surface-2 hover:text-fg",
  link: "border border-transparent text-accent-fg underline-offset-4 hover:underline px-0!",
};

const SIZES: Record<ButtonSize, string> = {
  xs: "h-7 gap-1 rounded-md px-2 text-xs",
  sm: "h-8 gap-1.5 rounded-md px-3 text-[13px]",
  md: "h-9 gap-2 rounded-lg px-3.5 text-sm",
  lg: "h-10 gap-2 rounded-lg px-4 text-sm",
};

const ICON_SIZES: Record<ButtonSize, string> = {
  xs: "h-7 w-7 rounded-md",
  sm: "h-8 w-8 rounded-md",
  md: "h-9 w-9 rounded-lg",
  lg: "h-10 w-10 rounded-lg",
};

interface CommonProps {
  variant?: ButtonVariant;
  size?: ButtonSize;
  loading?: boolean;
  icon?: React.ComponentType<{ className?: string }>;
  iconRight?: React.ComponentType<{ className?: string }>;
  /** Icon-only button. `aria-label` is then required for screen readers. */
  iconOnly?: boolean;
  /** Shown as a tooltip and announced when the button is disabled (e.g. missing role). */
  disabledReason?: string | null;
  tooltip?: React.ReactNode;
}

export type ButtonProps = CommonProps & React.ButtonHTMLAttributes<HTMLButtonElement>;

export function buttonClasses({
  variant = "secondary",
  size = "sm",
  iconOnly = false,
  className,
}: {
  variant?: ButtonVariant;
  size?: ButtonSize;
  iconOnly?: boolean;
  className?: string;
}) {
  return cn(
    "inline-flex shrink-0 select-none items-center justify-center whitespace-nowrap font-medium transition-colors duration-100 disabled:cursor-not-allowed disabled:opacity-50",
    VARIANTS[variant],
    iconOnly ? cn(ICON_SIZES[size], "p-0") : SIZES[size],
    className
  );
}

const iconCls = (size: ButtonSize) => (size === "xs" ? "h-3.5 w-3.5" : "h-4 w-4");

export const Button = React.forwardRef<HTMLButtonElement, ButtonProps>(function Button(
  {
    variant = "secondary",
    size = "sm",
    loading = false,
    icon: Icon,
    iconRight: IconRight,
    iconOnly = false,
    disabledReason,
    tooltip,
    className,
    children,
    disabled,
    type = "button",
    ...rest
  },
  ref
) {
  const isDisabled = disabled || loading || !!disabledReason;
  const btn = (
    <button
      ref={ref}
      type={type}
      disabled={isDisabled}
      aria-busy={loading || undefined}
      aria-disabled={isDisabled || undefined}
      className={buttonClasses({ variant, size, iconOnly, className })}
      {...rest}
    >
      {loading ? (
        <Loader2 className={cn(iconCls(size), "animate-spin")} aria-hidden />
      ) : Icon ? (
        <Icon className={iconCls(size)} aria-hidden />
      ) : null}
      {!iconOnly && children}
      {!iconOnly && IconRight && <IconRight className={iconCls(size)} aria-hidden />}
    </button>
  );
  const tip = disabledReason || tooltip || (iconOnly ? rest["aria-label"] : null);
  if (!tip) return btn;
  // Disabled buttons don't fire pointer events; wrap so the tooltip still shows.
  return (
    <Tooltip content={tip}>
      {isDisabled ? <span className="inline-flex" tabIndex={disabledReason ? 0 : -1}>{btn}</span> : btn}
    </Tooltip>
  );
});

type LinkButtonProps = CommonProps & LinkProps & { external?: false };
type AnchorButtonProps = CommonProps &
  React.AnchorHTMLAttributes<HTMLAnchorElement> & { href: string; external: true };

/** A link styled as a button. Use `external` + `href` for off-site links (opens new tab). */
export function LinkButton(props: LinkButtonProps | AnchorButtonProps) {
  const {
    variant = "secondary",
    size = "sm",
    icon: Icon,
    iconRight: IconRight,
    iconOnly = false,
    className,
    children,
    loading: _loading,
    disabledReason: _dr,
    tooltip: _tt,
    ...rest
  } = props as CommonProps & { className?: string; children?: React.ReactNode; external?: boolean };
  const cls = buttonClasses({ variant, size, iconOnly, className });
  const inner = (
    <>
      {Icon && <Icon className={iconCls(size)} aria-hidden />}
      {!iconOnly && children}
      {!iconOnly && IconRight && <IconRight className={iconCls(size)} aria-hidden />}
    </>
  );
  if ((props as AnchorButtonProps).external) {
    const { external: _e, ...a } = rest as AnchorButtonProps;
    return (
      <a {...a} target="_blank" rel="noreferrer noopener" className={cls}>
        {inner}
      </a>
    );
  }
  const { external: _e, ...l } = rest as LinkButtonProps;
  return (
    <Link {...(l as LinkProps)} className={cls}>
      {inner}
    </Link>
  );
}
