import { Navigate, Outlet, useLocation } from "react-router-dom";
import { useEffect, useState } from "react";
import { useAuth } from "@/context/AuthContext";
import { AppPillNav } from "@/components/smady/PillNav";
import { api } from "@/lib/api";

export function AppShell() {
  const { isAuthenticated, authLoading } = useAuth();
  const location = useLocation();
  const [billingAccess, setBillingAccess] = useState<boolean | null>(null);

  useEffect(() => {
    if (!isAuthenticated) {
      setBillingAccess(false);
      return;
    }
    setBillingAccess(null);
    api.get("/billing/status")
      .then(({ data }) => setBillingAccess(!!data.has_access))
      .catch(() => setBillingAccess(false));
  }, [isAuthenticated]);

  if (authLoading || (isAuthenticated && billingAccess === null)) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-bg text-sm text-muted" data-testid="app-shell-loading">
        Loading…
      </div>
    );
  }
  if (!isAuthenticated) return <Navigate to="/login" replace />;
  if (!billingAccess && !["/billing", "/profile"].includes(location.pathname)) return <Navigate to="/billing" replace />;
  return (
    <div className="relative min-h-screen bg-bg">
      <div className="blob-field" style={{ opacity: 0.25 }}>
        <div className="blob blob-orange" style={{ width: 420, height: 420, top: "-160px", right: "-120px" }} />
      </div>
      <div className="relative z-[1]">
        <AppPillNav />
        <main className="mx-auto max-w-7xl px-4 py-8">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
