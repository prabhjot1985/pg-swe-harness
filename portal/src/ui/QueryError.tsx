import { AlertCircle, Lock, RefreshCw, SearchX } from "lucide-react";
import { ApiError } from "../api/client";
import { Button } from "./Button";
import { EmptyState } from "./EmptyState";

export function getErrorMessage(err: unknown, fallback = "Something went wrong"): string {
  if (!err) return fallback;
  if (err instanceof Error) return err.message || fallback;
  if (typeof err === "string") return err;
  return fallback;
}

export function errorStatus(err: unknown): number | null {
  return err instanceof ApiError ? err.status : null;
}

/** Consistent error presentation for failed queries (403 / 404 / generic + retry). */
export function QueryError({
  error,
  onRetry,
  compact,
  title,
}: {
  error: unknown;
  onRetry?: () => void;
  compact?: boolean;
  title?: string;
}) {
  const status = errorStatus(error);
  if (status === 403) {
    return (
      <EmptyState
        compact={compact}
        icon={Lock}
        title="You don't have access"
        description={
          getErrorMessage(error).includes("role")
            ? getErrorMessage(error)
            : "Your account doesn't have permission to view this installation. Ask an organization admin to add you as a member."
        }
      />
    );
  }
  if (status === 404) {
    return (
      <EmptyState
        compact={compact}
        icon={SearchX}
        title="Not found"
        description="This item doesn't exist or was removed."
      />
    );
  }
  const requestId = error instanceof ApiError ? error.requestId : null;
  return (
    <EmptyState
      compact={compact}
      icon={AlertCircle}
      title={title ?? "Couldn't load this data"}
      description={
        <>
          {getErrorMessage(error)}
          {requestId && (
            <span className="mt-1 block font-mono text-xs text-fg-subtle">Request ID: {requestId}</span>
          )}
        </>
      }
      action={
        onRetry ? (
          <Button icon={RefreshCw} onClick={onRetry}>
            Try again
          </Button>
        ) : undefined
      }
    />
  );
}
