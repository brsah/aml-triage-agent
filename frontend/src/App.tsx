import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { NavLink, Navigate, Route, Routes } from "react-router-dom";

import { useAuth, type Permission } from "./auth";
import { AlertsPage } from "./pages/Alerts";
import { AnalyticsPage } from "./pages/Analytics";
import { ApprovalsPage } from "./pages/Approvals";
import { DashboardPage } from "./pages/Dashboard";
import { EvidencePage } from "./pages/Evidence";
import { InvestigationDetailPage } from "./pages/InvestigationDetail";
import { InvestigationsPage } from "./pages/Investigations";
import { LoginPage } from "./pages/Login";
import { SettingsPage } from "./pages/Settings";

const NAV: { to: string; label: string; needs: Permission }[] = [
  { to: "/", label: "Dashboard", needs: "read" },
  { to: "/alerts", label: "Alerts", needs: "read" },
  { to: "/investigations", label: "Investigations", needs: "read" },
  { to: "/evidence", label: "Evidence Explorer", needs: "read" },
  { to: "/approvals", label: "Approvals", needs: "read" },
  { to: "/analytics", label: "Analytics", needs: "read" },
  { to: "/settings", label: "Settings", needs: "read" },
];

export function makeQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: { queries: { retry: 1, staleTime: 10_000, refetchOnWindowFocus: false } },
  });
}

export function App({ queryClient = makeQueryClient() }: { queryClient?: QueryClient }) {
  const { session, logout, can } = useAuth();
  if (!session) return <LoginPage />;
  return (
    <QueryClientProvider client={queryClient}>
      <div className="shell">
        <nav className="nav" aria-label="Main">
          <div className="brand">Argus AI</div>
          {NAV.filter((n) => can(n.needs)).map((n) => (
            <NavLink key={n.to} to={n.to} end={n.to === "/"}>
              {n.label}
            </NavLink>
          ))}
          <div className="who">
            Signed in as <strong>{session.username}</strong> ({session.role})
            <div>
              <button className="linkish" onClick={logout}>
                Sign out
              </button>
            </div>
          </div>
        </nav>
        <main>
          <Routes>
            <Route path="/" element={<DashboardPage />} />
            <Route path="/alerts" element={<AlertsPage />} />
            <Route path="/investigations" element={<InvestigationsPage />} />
            <Route path="/investigations/:id" element={<InvestigationDetailPage />} />
            <Route path="/evidence" element={<EvidencePage />} />
            <Route path="/approvals" element={<ApprovalsPage />} />
            <Route path="/analytics" element={<AnalyticsPage />} />
            <Route path="/settings" element={<SettingsPage />} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </main>
      </div>
    </QueryClientProvider>
  );
}
