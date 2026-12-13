import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { SignIn } from "../SignIn";
import { ThemeProvider } from "../../context/ThemeContext";
import { TooltipProvider } from "../../ui";

let mockAuthState = {
  loading: false,
  me: {
    authenticated: false,
    oauth_enabled: true,
    operator_login_enabled: true,
    github_app_slug: "agentharness",
    install_url: null,
    user: null,
    installations: [],
  },
  config: null,
  installations: [],
  selectedId: null,
  activeInstallation: null,
  activeRole: "admin" as const,
  can: () => true,
  sessionExpired: false,
  clearSessionExpired: vi.fn(),
  setSelectedId: vi.fn(),
  reload: vi.fn(async () => {}),
  refreshInstallations: vi.fn(async () => {}),
  logout: vi.fn(async () => {}),
  logoutAll: vi.fn(async () => {}),
};

vi.mock("../../context/AuthContext", () => ({
  useAuth: () => mockAuthState,
}));

function renderSignIn() {
  const qc = new QueryClient();
  return render(
    <QueryClientProvider client={qc}>
      <ThemeProvider>
        <TooltipProvider>
          <MemoryRouter>
            <SignIn />
          </MemoryRouter>
        </TooltipProvider>
      </ThemeProvider>
    </QueryClientProvider>
  );
}

describe("SignIn", () => {
  it("shows GitHub OAuth prominently and hides operator token behind disclosure", async () => {
    const user = userEvent.setup();
    renderSignIn();

    expect(screen.getByRole("link", { name: /Sign in with GitHub/i })).toBeInTheDocument();
    expect(screen.queryByPlaceholderText(/Enter operator token/i)).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /Use operator token/i }));
    expect(screen.getByPlaceholderText(/Enter operator token/i)).toBeInTheDocument();
  });

  it("shows session expired banner when sessionExpired is true", () => {
    mockAuthState = { ...mockAuthState, sessionExpired: true };
    renderSignIn();
    expect(screen.getByText(/Your session expired/i)).toBeInTheDocument();
  });
});
