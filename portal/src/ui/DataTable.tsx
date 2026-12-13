import React, { useMemo, useState } from "react";
import { ArrowDown, ArrowUp, ChevronsUpDown } from "lucide-react";
import { useNavigate } from "react-router-dom";
import { cn } from "./cn";
import { Skeleton } from "./Skeleton";
import { QueryError } from "./QueryError";

export interface Column<T> {
  id: string;
  header: React.ReactNode;
  cell: (row: T) => React.ReactNode;
  /** Enables client-side sorting on this column. */
  sortValue?: (row: T) => string | number | null | undefined;
  align?: "left" | "right" | "center";
  className?: string;
  headerClassName?: string;
  /** Hide on narrow screens. */
  hideBelow?: "sm" | "md" | "lg" | "xl";
  width?: string;
}

const HIDE: Record<NonNullable<Column<unknown>["hideBelow"]>, string> = {
  sm: "hidden sm:table-cell",
  md: "hidden md:table-cell",
  lg: "hidden lg:table-cell",
  xl: "hidden xl:table-cell",
};

export interface DataTableProps<T> {
  rows: T[] | undefined;
  columns: Column<T>[];
  rowKey: (row: T) => string | number;
  caption: string;
  loading?: boolean;
  error?: unknown;
  onRetry?: () => void;
  empty?: React.ReactNode;
  /** Navigate on row click / Enter. Interactive children should stopPropagation. */
  rowHref?: (row: T) => string | null;
  onRowClick?: (row: T) => void;
  rowClassName?: (row: T) => string | undefined;
  maxHeight?: string;
  initialSort?: { id: string; dir: "asc" | "desc" };
  skeletonRows?: number;
  className?: string;
}

export function DataTable<T>({
  rows,
  columns,
  rowKey,
  caption,
  loading,
  error,
  onRetry,
  empty,
  rowHref,
  onRowClick,
  rowClassName,
  maxHeight,
  initialSort,
  skeletonRows = 6,
  className,
}: DataTableProps<T>) {
  const navigate = useNavigate();
  const [sort, setSort] = useState<{ id: string; dir: "asc" | "desc" } | null>(initialSort ?? null);

  const sorted = useMemo(() => {
    if (!rows || !sort) return rows;
    const col = columns.find((c) => c.id === sort.id);
    if (!col?.sortValue) return rows;
    const sv = col.sortValue;
    return [...rows].sort((a, b) => {
      const va = sv(a);
      const vb = sv(b);
      if (va == null && vb == null) return 0;
      if (va == null) return 1;
      if (vb == null) return -1;
      const r = typeof va === "number" && typeof vb === "number" ? va - vb : String(va).localeCompare(String(vb));
      return sort.dir === "asc" ? r : -r;
    });
  }, [rows, sort, columns]);

  const toggleSort = (id: string) =>
    setSort((s) => (s?.id === id ? (s.dir === "asc" ? { id, dir: "desc" } : null) : { id, dir: "asc" }));

  const clickable = !!rowHref || !!onRowClick;
  const activate = (row: T) => {
    if (onRowClick) return onRowClick(row);
    const href = rowHref?.(row);
    if (href) navigate(href);
  };

  const alignCls = (a?: string) => (a === "right" ? "text-right" : a === "center" ? "text-center" : "text-left");

  return (
    <div className={cn("relative overflow-auto", className)} style={maxHeight ? { maxHeight } : undefined}>
      <table className="w-full border-collapse text-sm">
        <caption className="sr-only">{caption}</caption>
        <thead className="sticky top-0 z-[1] bg-surface-2/95 backdrop-blur supports-[backdrop-filter]:bg-surface-2/80">
          <tr className="border-b border-border">
            {columns.map((c) => {
              const active = sort?.id === c.id;
              return (
                <th
                  key={c.id}
                  scope="col"
                  style={c.width ? { width: c.width } : undefined}
                  aria-sort={active ? (sort!.dir === "asc" ? "ascending" : "descending") : undefined}
                  className={cn(
                    "px-[var(--cell-px)] py-2.5 text-xs font-medium whitespace-nowrap text-fg-subtle first:pl-5 last:pr-5",
                    alignCls(c.align),
                    c.hideBelow && HIDE[c.hideBelow],
                    c.headerClassName
                  )}
                >
                  {c.sortValue ? (
                    <button
                      type="button"
                      onClick={() => toggleSort(c.id)}
                      className={cn(
                        "inline-flex items-center gap-1 rounded hover:text-fg",
                        active && "text-fg",
                        c.align === "right" && "flex-row-reverse"
                      )}
                    >
                      {c.header}
                      {active ? (
                        sort!.dir === "asc" ? <ArrowUp className="h-3 w-3" /> : <ArrowDown className="h-3 w-3" />
                      ) : (
                        <ChevronsUpDown className="h-3 w-3 opacity-50" />
                      )}
                    </button>
                  ) : (
                    c.header
                  )}
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody className="divide-y divide-border">
          {error && !rows?.length ? (
            <tr>
              <td colSpan={columns.length} className="p-0">
                <QueryError error={error} onRetry={onRetry} compact />
              </td>
            </tr>
          ) : loading && !rows ? (
            Array.from({ length: skeletonRows }).map((_, i) => (
              <tr key={`sk-${i}`}>
                {columns.map((c, j) => (
                  <td key={c.id} className={cn("px-[var(--cell-px)] py-[var(--row-py)] first:pl-5 last:pr-5", c.hideBelow && HIDE[c.hideBelow])}>
                    <Skeleton className={cn("h-4", j === 0 ? "w-3/4" : "w-16", c.align === "right" && "ml-auto")} />
                  </td>
                ))}
              </tr>
            ))
          ) : !sorted?.length ? (
            <tr>
              <td colSpan={columns.length} className="p-0">
                {empty ?? <div className="px-5 py-10 text-center text-sm text-fg-subtle">No results.</div>}
              </td>
            </tr>
          ) : (
            sorted.map((row) => (
              <tr
                key={rowKey(row)}
                tabIndex={clickable ? 0 : undefined}
                onClick={clickable ? () => activate(row) : undefined}
                onKeyDown={
                  clickable
                    ? (e) => {
                        if (e.target === e.currentTarget && e.key === "Enter") activate(row);
                      }
                    : undefined
                }
                className={cn(
                  "transition-colors",
                  clickable && "cursor-pointer hover:bg-surface-2/60 focus-visible:bg-surface-2/60",
                  rowClassName?.(row)
                )}
              >
                {columns.map((c) => (
                  <td
                    key={c.id}
                    className={cn(
                      "px-[var(--cell-px)] py-[var(--row-py)] align-middle first:pl-5 last:pr-5",
                      alignCls(c.align),
                      c.hideBelow && HIDE[c.hideBelow],
                      c.className
                    )}
                  >
                    {c.cell(row)}
                  </td>
                ))}
              </tr>
            ))
          )}
        </tbody>
      </table>
    </div>
  );
}

/** Wrap interactive cell content so clicks don't trigger the row navigation. */
export function StopRowClick({ children, className }: { children: React.ReactNode; className?: string }) {
  return (
    <div
      className={className}
      onClick={(e) => e.stopPropagation()}
      onKeyDown={(e) => e.stopPropagation()}
    >
      {children}
    </div>
  );
}
