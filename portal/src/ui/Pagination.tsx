import { ChevronLeft, ChevronRight } from "lucide-react";
import { fmtNum } from "../lib/format";
import { Button } from "./Button";
import { cn } from "./cn";

export function Pagination({
  total,
  offset,
  limit,
  count,
  onPageChange,
  className,
  noun = "results",
}: {
  total: number;
  offset: number;
  limit: number;
  count: number;
  onPageChange: (offset: number) => void;
  className?: string;
  noun?: string;
}) {
  if (total === 0) return null;
  const start = offset + 1;
  const end = offset + count;
  const page = Math.floor(offset / limit) + 1;
  const pages = Math.max(1, Math.ceil(total / limit));
  return (
    <nav
      aria-label="Pagination"
      className={cn("flex flex-wrap items-center justify-between gap-3 border-t border-border px-5 py-3", className)}
    >
      <p className="text-[13px] text-fg-muted">
        Showing <span className="font-medium text-fg tabular">{fmtNum(start)}</span>–
        <span className="font-medium text-fg tabular">{fmtNum(end)}</span> of{" "}
        <span className="font-medium text-fg tabular">{fmtNum(total)}</span> {noun}
      </p>
      <div className="flex items-center gap-2">
        <span className="text-[13px] text-fg-subtle tabular">
          Page {page} of {pages}
        </span>
        <Button
          size="sm"
          icon={ChevronLeft}
          iconOnly
          aria-label="Previous page"
          disabled={offset === 0}
          onClick={() => onPageChange(Math.max(0, offset - limit))}
        />
        <Button
          size="sm"
          icon={ChevronRight}
          iconOnly
          aria-label="Next page"
          disabled={end >= total}
          onClick={() => onPageChange(offset + limit)}
        />
      </div>
    </nav>
  );
}
