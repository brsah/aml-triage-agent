import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { NavLink, Navigate, Route, Routes } from "react-router-dom";

import { useAuth, type Permission } from "./auth";
import { Brand, Icon, type IconName } from "./components/art";
import { AlertsPage } from "./pages/Alerts";
import { AnalyticsPage } from "./pages/Analytics";
import { ApprovalsPage } from "./pages/Approvals";
import { DashboardPage } from "./pages/Dashboard";
import { EvidencePage } from "./pages/Evidence";
import { InvestigationDetailPage } from "./pages/InvestigationDetail";
import { InvestigationsPage } from "./pages/Investigations";
import { LoginPage } from "./pages/Login";
import { SettingsPage } from "./pages/Settings";

const NAV: { to: string; label: string; icon: IconName; needs: Permission }[] = [
  { to: "/", label: "Dashboard", icon: "dashboard", needs: "read" },
  { to: "/alerts", label: "Alerts", icon: "alerts", needs: "read" },
  { to: "/investigations", label: "Investigations", icon: "investigations", needs: "read" },
  { to: "/evidence", label: "Evidence Explorer", icon: "evidence", needs: "read" },
  { to: "/approvals", label: "Approvals", icon: "approvals", needs: "read" },
  { to: "/analytics", label: "Analytics", icon: "analytics", needs: "read" },
  { to: "/settings", label: "Settings", icon: "settings", needs: "read" },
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
          <Brand />
          {NAV.filter((n) => can(n.needs)).map((n) => (
            <NavLink key={n.to} to={n.to} end={n.to === "/"}>
              <Icon name={n.icon} />
              {n.label}
            </NavLink>
          ))}
          <div className="who">
            <span>
              Signed in as <strong>{session.username}</strong>
            </span>
            <button onClick={logout}>Sign out</button>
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
