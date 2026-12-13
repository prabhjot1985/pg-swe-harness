import React, { useId } from "react";
import { ChevronDown, Search, X } from "lucide-react";
import { Switch as RSwitch, Tabs as RTabs, ToggleGroup } from "radix-ui";
import { cn } from "./cn";

const controlBase =
  "w-full rounded-lg border bg-surface text-sm text-fg placeholder:text-fg-subtle shadow-sm transition-colors focus:outline-none focus:ring-2 focus:ring-accent/30 disabled:cursor-not-allowed disabled:opacity-60";
const controlBorder = (invalid?: boolean) =>
  invalid ? "border-danger focus:border-danger focus:ring-danger/25" : "border-border-strong focus:border-accent";

export type ControlSize = "sm" | "md";
const controlSize = (s: ControlSize) => (s === "sm" ? "h-8 px-2.5 text-[13px]" : "h-9 px-3");

// ---------------------------------------------------------------------------
// Field: label + control + hint/error, wires up aria-describedby / aria-invalid
// ---------------------------------------------------------------------------

interface FieldCtx {
  id: string;
  describedBy?: string;
  invalid: boolean;
}
const FieldContext = React.createContext<FieldCtx | null>(null);
const useField = () => React.useContext(FieldContext);

export function Field({
  label,
  hint,
  error,
  required,
  children,
  className,
  labelAside,
}: {
  label: React.ReactNode;
  hint?: React.ReactNode;
  error?: React.ReactNode;
  required?: boolean;
  children: React.ReactNode;
  className?: string;
  labelAside?: React.ReactNode;
}) {
  const id = useId();
  const hintId = hint ? `${id}-hint` : undefined;
  const errId = error ? `${id}-err` : undefined;
  const describedBy = [errId, hintId].filter(Boolean).join(" ") || undefined;
  return (
    <FieldContext.Provider value={{ id, describedBy, invalid: !!error }}>
      <div className={cn("space-y-1.5", className)}>
        <div className="flex items-center justify-between gap-2">
          <label htmlFor={id} className="text-[13px] font-medium text-fg">
            {label}
            {required && (
              <span className="ml-0.5 text-danger-fg" aria-hidden>
                *
              </span>
            )}
          </label>
          {labelAside}
        </div>
        {children}
        {error ? (
          <p id={errId} className="text-xs text-danger-fg" role="alert">
            {error}
          </p>
        ) : hint ? (
          <p id={hintId} className="text-xs text-fg-subtle">
            {hint}
          </p>
        ) : null}
      </div>
    </FieldContext.Provider>
  );
}

export type InputProps = React.InputHTMLAttributes<HTMLInputElement> & {
  invalid?: boolean;
  controlSize?: ControlSize;
  leadingIcon?: React.ComponentType<{ className?: string }>;
  trailing?: React.ReactNode;
};

export const Input = React.forwardRef<HTMLInputElement, InputProps>(function Input(
  { className, invalid, controlSize: size = "md", leadingIcon: Lead, trailing, id, ...rest },
  ref
) {
  const f = useField();
  const bad = invalid ?? f?.invalid;
  const input = (
    <input
      ref={ref}
      id={id ?? f?.id}
      aria-invalid={bad || undefined}
      aria-describedby={f?.describedBy}
      className={cn(
        controlBase,
        controlBorder(bad),
        controlSize(size),
        Lead && (size === "sm" ? "pl-8" : "pl-9"),
        trailing ? "pr-10" : undefined,
        className
      )}
      {...rest}
    />
  );
  if (!Lead && !trailing) return input;
  return (
    <div className="relative">
      {Lead && (
        <Lead
          className={cn(
            "pointer-events-none absolute top-1/2 -translate-y-1/2 text-fg-subtle",
            size === "sm" ? "left-2.5 h-3.5 w-3.5" : "left-3 h-4 w-4"
          )}
        />
      )}
      {input}
      {trailing && <div className="absolute inset-y-0 right-1.5 flex items-center">{trailing}</div>}
    </div>
  );
});

export function SearchInput({
  value,
  onChange,
  placeholder = "Search…",
  className,
  controlSize = "sm",
  "aria-label": ariaLabel,
}: {
  value: string;
  onChange: (v: string) => void;
  placeholder?: string;
  className?: string;
  controlSize?: ControlSize;
  "aria-label"?: string;
}) {
  return (
    <div className={cn("relative w-full sm:w-64", className)}>
      <Input
        type="search"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder={placeholder}
        aria-label={ariaLabel ?? placeholder}
        controlSize={controlSize}
        leadingIcon={Search}
        className="[&::-webkit-search-cancel-button]:hidden"
        trailing={
          value ? (
            <button
              type="button"
              onClick={() => onChange("")}
              className="rounded p-1 text-fg-subtle hover:bg-surface-2 hover:text-fg"
              aria-label="Clear search"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          ) : null
        }
      />
    </div>
  );
}

export type SelectProps = React.SelectHTMLAttributes<HTMLSelectElement> & {
  invalid?: boolean;
  controlSize?: ControlSize;
};

export const Select = React.forwardRef<HTMLSelectElement, SelectProps>(function Select(
  { className, invalid, controlSize: size = "md", id, children, ...rest },
  ref
) {
  const f = useField();
  const bad = invalid ?? f?.invalid;
  return (
    <div className={cn("relative", className)}>
      <select
        ref={ref}
        id={id ?? f?.id}
        aria-invalid={bad || undefined}
        aria-describedby={f?.describedBy}
        className={cn(controlBase, controlBorder(bad), controlSize(size), "appearance-none pr-8")}
        {...rest}
      >
        {children}
      </select>
      <ChevronDown className="pointer-events-none absolute top-1/2 right-2.5 h-4 w-4 -translate-y-1/2 text-fg-subtle" />
    </div>
  );
});

export const Textarea = React.forwardRef<
  HTMLTextAreaElement,
  React.TextareaHTMLAttributes<HTMLTextAreaElement> & { invalid?: boolean }
>(function Textarea({ className, invalid, id, ...rest }, ref) {
  const f = useField();
  const bad = invalid ?? f?.invalid;
  return (
    <textarea
      ref={ref}
      id={id ?? f?.id}
      aria-invalid={bad || undefined}
      aria-describedby={f?.describedBy}
      className={cn(controlBase, controlBorder(bad), "min-h-20 px-3 py-2", className)}
      {...rest}
    />
  );
});

export function Switch({
  checked,
  onCheckedChange,
  disabled,
  label,
  description,
  id,
  size = "md",
  "aria-label": ariaLabel,
}: {
  checked: boolean;
  onCheckedChange: (v: boolean) => void;
  disabled?: boolean;
  label?: React.ReactNode;
  description?: React.ReactNode;
  id?: string;
  size?: "sm" | "md";
  "aria-label"?: string;
}) {
  const auto = useId();
  const f = useField();
  const sid = id ?? f?.id ?? auto;
  const control = (
    <RSwitch.Root
      id={sid}
      checked={checked}
      onCheckedChange={onCheckedChange}
      disabled={disabled}
      aria-label={label ? undefined : ariaLabel}
      className={cn(
        "relative inline-flex shrink-0 items-center rounded-full border border-transparent transition-colors disabled:cursor-not-allowed disabled:opacity-50",
        "bg-border-strong data-[state=checked]:bg-accent",
        size === "sm" ? "h-4.5 w-8" : "h-5.5 w-10"
      )}
    >
      <RSwitch.Thumb
        className={cn(
          "block rounded-full bg-white shadow transition-transform",
          size === "sm"
            ? "h-3.5 w-3.5 translate-x-0.5 data-[state=checked]:translate-x-[0.95rem]"
            : "h-4.5 w-4.5 translate-x-0.5 data-[state=checked]:translate-x-[1.1rem]"
        )}
      />
    </RSwitch.Root>
  );
  if (!label) return control;
  return (
    <div className="flex items-start gap-3">
      <div className="pt-0.5">{control}</div>
      <label htmlFor={sid} className="min-w-0 cursor-pointer">
        <span className="block text-[13px] font-medium text-fg">{label}</span>
        {description && <span className="block text-xs text-fg-subtle">{description}</span>}
      </label>
    </div>
  );
}

export function Checkbox({
  checked,
  onChange,
  label,
  disabled,
}: {
  checked: boolean;
  onChange: (v: boolean) => void;
  label: React.ReactNode;
  disabled?: boolean;
}) {
  return (
    <label className={cn("inline-flex items-center gap-2 text-[13px] text-fg-muted", disabled ? "opacity-60" : "cursor-pointer")}>
      <input
        type="checkbox"
        checked={checked}
        disabled={disabled}
        onChange={(e) => onChange(e.target.checked)}
        className="h-4 w-4 rounded border-border-strong accent-[var(--accent)]"
      />
      {label}
    </label>
  );
}

export function SegmentedControl<T extends string>({
  value,
  onChange,
  options,
  size = "sm",
  "aria-label": ariaLabel,
  className,
}: {
  value: T;
  onChange: (v: T) => void;
  options: Array<{ value: T; label: React.ReactNode; count?: number }>;
  size?: "xs" | "sm";
  "aria-label": string;
  className?: string;
}) {
  return (
    <ToggleGroup.Root
      type="single"
      value={value}
      onValueChange={(v) => v && onChange(v as T)}
      aria-label={ariaLabel}
      className={cn("inline-flex rounded-lg border border-border bg-surface-2 p-0.5", className)}
    >
      {options.map((o) => (
        <ToggleGroup.Item
          key={o.value}
          value={o.value}
          className={cn(
            "inline-flex items-center gap-1.5 rounded-md font-medium text-fg-muted transition-colors hover:text-fg",
            "data-[state=on]:bg-surface data-[state=on]:text-fg data-[state=on]:shadow-sm",
            size === "xs" ? "h-6 px-2 text-xs" : "h-7 px-2.5 text-[13px]"
          )}
        >
          {o.label}
          {o.count != null && (
            <span className="rounded bg-surface-3 px-1.5 text-[11px] tabular text-fg-muted">{o.count}</span>
          )}
        </ToggleGroup.Item>
      ))}
    </ToggleGroup.Root>
  );
}

export const Tabs = RTabs.Root;

export function TabsList({ children, className, "aria-label": ariaLabel }: { children: React.ReactNode; className?: string; "aria-label"?: string }) {
  return (
    <RTabs.List
      aria-label={ariaLabel}
      className={cn("flex items-center gap-1 overflow-x-auto border-b border-border", className)}
    >
      {children}
    </RTabs.List>
  );
}

export function TabsTrigger({
  value,
  children,
  count,
  icon: Icon,
}: {
  value: string;
  children: React.ReactNode;
  count?: number | null;
  icon?: React.ComponentType<{ className?: string }>;
}) {
  return (
    <RTabs.Trigger
      value={value}
      className={cn(
        "-mb-px inline-flex items-center gap-2 whitespace-nowrap border-b-2 border-transparent px-3 py-2.5 text-sm font-medium text-fg-muted transition-colors hover:text-fg",
        "data-[state=active]:border-accent data-[state=active]:text-fg"
      )}
    >
      {Icon && <Icon className="h-4 w-4" />}
      {children}
      {count != null && (
        <span className="rounded-full bg-surface-2 px-1.5 py-px text-[11px] tabular text-fg-muted">{count}</span>
      )}
    </RTabs.Trigger>
  );
}

export const TabsContent = ({ value, children, className }: { value: string; children: React.ReactNode; className?: string }) => (
  <RTabs.Content value={value} className={cn("pt-5 focus-visible:outline-none", className)}>
    {children}
  </RTabs.Content>
);

export function Kbd({ children, className }: { children: React.ReactNode; className?: string }) {
  return (
    <kbd
      className={cn(
        "inline-flex h-5 min-w-5 items-center justify-center rounded border border-border bg-surface-2 px-1 font-sans text-[11px] font-medium text-fg-subtle",
        className
      )}
    >
      {children}
    </kbd>
  );
}
