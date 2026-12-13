import { QueryClient, QueryClientProvider, useIsFetching } from "@tanstack/react-query";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { Toaster } from "sonner";
import { Layout } from "./components/Layout";
import { SignIn } from "./components/SignIn";
import { AuthProvider, useAuth } from "./context/AuthContext";
import { ThemeProvider, useTheme } from "./context/ThemeContext";
import { DashboardPage } from "./pages/DashboardPage";
import { OnboardingPage } from "./pages/OnboardingPage";
import { ReviewsPage } from "./pages/ReviewsPage";
import { SettingsPage } from "./pages/SettingsPage";
import { ShadowReviewsPage } from "./pages/ShadowReviewsPage";
import { TaskDetailPage } from "./pages/TaskDetailPage";
import { TasksPage } from "./pages/TasksPage";
import { WikiRulesPage } from "./pages/WikiRulesPage";
import { ConfirmProvider, ErrorBoundary, PageSkeleton, TooltipProvider, TopProgress } from "./ui";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 15_000,
      retry: 1,
      refetchOnWindowFocus: false,
    },
  },
});

function ThemedToaster() {
  const { isDark } = useTheme();
  return (
    <Toaster
      theme={isDark ? "dark" : "light"}
      position="bottom-right"
      richColors
      closeButton
      toastOptions={{
        classNames: {
          toast: "border border-border bg-surface text-fg shadow-pop",
        },
      }}
    />
  );
}

function FetchProgress() {
  const fetching = useIsFetching();
  return <TopProgress active={fetching > 0} />;
}

function PortalRouter() {
  const { loading, me } = useAuth();

  if (loading && !me) {
    return (
      <div className="mx-auto max-w-5xl px-6 py-10">
        <PageSkeleton />
      </div>
    );
  }

  if (!me?.authenticated) {
    return <SignIn />;
  }

  return (
    <Layout>
      <Routes>
        <Route path="/" element={<DashboardPage />} />
        <Route path="/tasks" element={<TasksPage />} />
        <Route path="/tasks/:taskId" element={<TaskDetailPage />} />
        <Route path="/onboarding" element={<OnboardingPage />} />
        <Route path="/settings" element={<SettingsPage />} />
        <Route path="/reviews" element={<ReviewsPage />} />
        <Route path="/shadow" element={<ShadowReviewsPage />} />
        <Route path="/wiki" element={<WikiRulesPage />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </Layout>
  );
}

export function App() {
  return (
    <ErrorBoundary>
      <QueryClientProvider client={queryClient}>
        <ThemeProvider>
          <TooltipProvider>
            <ConfirmProvider>
              <BrowserRouter>
                <AuthProvider>
                  <FetchProgress />
                  <PortalRouter />
                  <ThemedToaster />
                </AuthProvider>
              </BrowserRouter>
            </ConfirmProvider>
          </TooltipProvider>
        </ThemeProvider>
      </QueryClientProvider>
    </ErrorBoundary>
  );
}

export default App;
