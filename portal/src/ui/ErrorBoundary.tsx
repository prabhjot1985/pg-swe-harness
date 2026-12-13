import React from "react";
import { AlertTriangle, Check, Copy, RotateCw } from "lucide-react";
import { BUILD } from "../brand";
import { Button } from "./Button";

interface State {
  error: Error | null;
  copied: boolean;
}

export class ErrorBoundary extends React.Component<{ children: React.ReactNode }, State> {
  state: State = { error: null, copied: false };

  static getDerivedStateFromError(error: Error): Partial<State> {
    return { error };
  }

  copyDiagnostics = async () => {
    const { error } = this.state;
    const payload = [
      `version: ${BUILD.version} (${BUILD.commit})`,
      `url: ${window.location.pathname}${window.location.search}`,
      `time: ${new Date().toISOString()}`,
      `error: ${error?.name}: ${error?.message}`,
      error?.stack ? `stack:\n${error.stack}` : "",
    ]
      .filter(Boolean)
      .join("\n");
    try {
      await navigator.clipboard.writeText(payload);
      this.setState({ copied: true });
      setTimeout(() => this.setState({ copied: false }), 2000);
    } catch {
      // clipboard unavailable
    }
  };

  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div className="flex min-h-screen items-center justify-center bg-canvas p-6 text-fg">
        <div className="w-full max-w-lg rounded-xl border border-border bg-surface p-6 shadow-pop">
          <div className="flex items-start gap-3">
            <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-danger/10 text-danger-fg">
              <AlertTriangle className="h-5 w-5" />
            </div>
            <div className="min-w-0 flex-1">
              <h1 className="text-base font-semibold text-fg">Something went wrong</h1>
              <p className="mt-1 text-sm text-fg-muted">
                An unexpected error interrupted rendering. Reload the page or copy diagnostics for support.
              </p>
            </div>
          </div>
          <pre className="mt-4 max-h-40 overflow-auto rounded-lg border border-border bg-surface-2 p-3 font-mono text-xs text-danger-fg">
            {this.state.error.message || String(this.state.error)}
          </pre>
          <div className="mt-5 flex flex-wrap items-center justify-between gap-2">
            <span className="font-mono text-xs text-fg-subtle">
              v{BUILD.version} · {BUILD.commit}
            </span>
            <div className="flex items-center gap-2">
              <Button
                variant="secondary"
                icon={this.state.copied ? Check : Copy}
                onClick={() => void this.copyDiagnostics()}
              >
                {this.state.copied ? "Copied" : "Copy diagnostics"}
              </Button>
              <Button variant="primary" icon={RotateCw} onClick={() => window.location.reload()}>
                Reload page
              </Button>
            </div>
          </div>
        </div>
      </div>
    );
  }
}
