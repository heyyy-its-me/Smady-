import { Navigate, Outlet, useLocation } from "react-router-dom";
import { useEffect, useState } from "react";
import { useAuth } from "@/context/AuthContext";
import { AppPillNav } from "@/components/smady/PillNav";
import { api } from "@/lib/api";
import {
  classifyBillingResponse,
  getAppShellDecision,
  isBillingAccessExemptPath,
  type BillingStatus,
} from "@/lib/billingRouteAccess.mjs";

export function AppShell() {
  const { isAuthenticated, authLoading } = useAuth();
  const location = useLocation();
  const [billingStatus, setBillingStatus] = useState<BillingStatus>("loading");
  const [retryCount, setRetryCount] = useState(0);

  useEffect(() => {
    if (authLoading) return;
    if (!isAuthenticated) {
      setBillingStatus("restricted");
      return;
    }

    let active = true;
    setBillingStatus("loading");
    api.get("/billing/status")
      .then(({ data }) => {
        if (active) setBillingStatus(classifyBillingResponse(data));
      })
      .catch(() => {
        if (active) setBillingStatus("error");
      });
    return () => {
      active = false;
    };
  }, [authLoading, isAuthenticated, retryCount]);

  const decision = getAppShellDecision({
    authLoading,
    isAuthenticated,
    billingStatus,
    isAccessExempt: isBillingAccessExemptPath(location.pathname),
  });

  if (decision === "loading") {
    return (
      <div className="flex min-h-screen items-center justify-center bg-bg text-sm text-muted" data-testid="app-shell-loading">
        Loading…
      </div>
    );
  }
  if (decision === "login") return <Navigate to="/login" replace />;
  if (decision === "billing") return <Navigate to="/billing" replace />;
  if (decision === "verification-error") {
    return (
      <main className="flex min-h-screen items-center justify-center bg-bg px-4">
        <section className="w-full max-w-md rounded-2xl border border-border bg-surface p-6 text-center shadow-card" role="alert" data-testid="app-shell-access-error">
          <h1 className="text-lg font-bold text-ink">Unable to verify workspace access</h1>
          <p className="mt-2 text-sm text-muted">Smady could not check your subscription status. Your modules remain locked until access can be verified.</p>
          <button
            type="button"
            className="mt-5 min-h-10 rounded-xl bg-primary-600 px-4 text-sm font-semibold text-white hover:bg-primary-700"
            onClick={() => setRetryCount((count) => count + 1)}
            data-testid="app-shell-access-retry"
          >
            Try again
          </button>
        </section>
      </main>
    );
  }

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
