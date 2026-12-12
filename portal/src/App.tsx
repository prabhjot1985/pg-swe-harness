import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { Layout } from "./components/Layout";
import { SignIn } from "./components/SignIn";
import { AuthProvider, useAuth } from "./context/AuthContext";
import { ThemeProvider } from "./context/ThemeContext";
import { DashboardPage } from "./pages/DashboardPage";
import { OnboardingPage } from "./pages/OnboardingPage";
import { ReviewsPage } from "./pages/ReviewsPage";
import { ShadowReviewsPage } from "./pages/ShadowReviewsPage";
import { TaskDetailPage } from "./pages/TaskDetailPage";
import { TasksPage } from "./pages/TasksPage";
import { WikiRulesPage } from "./pages/WikiRulesPage";

function PortalRouter() {
  const { loading, me } = useAuth();

  if (loading && !me) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-zinc-950 text-sm text-zinc-400">
        Loading portal...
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
    <ThemeProvider>
      <BrowserRouter>
        <AuthProvider>
          <PortalRouter />
        </AuthProvider>
      </BrowserRouter>
    </ThemeProvider>
  );
}

export default App;
