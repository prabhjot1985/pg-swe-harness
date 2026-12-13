import { useEffect, useState } from "react";
import { Clock } from "lucide-react";
import { useAuth } from "../context/AuthContext";
import { fmtRelative } from "../lib/format";
import { Button, Dialog } from "../ui";

const WARN_BEFORE_MS = 5 * 60 * 1000;

/** Warns the user shortly before their session cookie expires. */
export function SessionGuard() {
  const { me, reload, logout } = useAuth();
  const [warnOpen, setWarnOpen] = useState(false);
  const [dismissedFor, setDismissedFor] = useState<string | null>(null);
  const expiresAt = me?.user?.session_expires_at ?? null;

  useEffect(() => {
    if (!expiresAt) {
      setWarnOpen(false);
      return;
    }
    const check = () => {
      const msLeft = new Date(expiresAt).getTime() - Date.now();
      if (msLeft > 0 && msLeft <= WARN_BEFORE_MS && dismissedFor !== expiresAt) {
        setWarnOpen(true);
      }
    };
    check();
    const id = setInterval(check, 30_000);
    return () => clearInterval(id);
  }, [expiresAt, dismissedFor]);

  if (!expiresAt) return null;

  return (
    <Dialog
      open={warnOpen}
      onOpenChange={(v) => {
        if (!v) setDismissedFor(expiresAt);
        setWarnOpen(v);
      }}
      size="sm"
      title={
        <span className="flex items-center gap-2">
          <Clock className="h-4 w-4 text-warning-fg" />
          Session expiring soon
        </span>
      }
      description={`Your portal session expires ${fmtRelative(expiresAt)}.`}
      footer={
        <>
          <Button
            variant="secondary"
            onClick={() => {
              setWarnOpen(false);
              void logout();
            }}
          >
            Sign out
          </Button>
          <Button
            variant="primary"
            onClick={() => {
              setDismissedFor(expiresAt);
              setWarnOpen(false);
              void reload();
            }}
          >
            Continue working
          </Button>
        </>
      }
    />
  );
}
