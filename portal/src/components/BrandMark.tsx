import { BRAND } from "../brand";
import { cn } from "../ui/cn";

export function BrandMark({
  collapsed = false,
  subtitle,
  className,
}: {
  collapsed?: boolean;
  subtitle?: string;
  className?: string;
}) {
  return (
    <div className={cn("flex items-center gap-2.5", className)}>
      <svg
        viewBox="0 0 32 32"
        fill="none"
        xmlns="http://www.w3.org/2000/svg"
        className="h-8 w-8 shrink-0"
        aria-hidden
      >
        <rect width="32" height="32" rx="8" fill="var(--accent)" />
        <path
          d="M9 21.5 14.5 10h3L23 21.5h-3.2l-1.1-2.5h-5.4l-1.1 2.5H9Zm5.3-5h3.4L16 12.6l-1.7 3.9Z"
          fill="var(--on-accent)"
        />
      </svg>
      {!collapsed && (
        <div className="min-w-0">
          <div className="truncate text-sm font-semibold leading-none text-fg">{BRAND.name}</div>
          {subtitle && <div className="mt-1 truncate text-xs text-fg-subtle">{subtitle}</div>}
        </div>
      )}
    </div>
  );
}
