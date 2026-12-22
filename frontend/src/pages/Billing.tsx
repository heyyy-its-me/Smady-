import { useCallback, useEffect, useMemo, useState } from "react";
import { ArrowRight, CheckCircle2, CreditCard, RefreshCw } from "lucide-react";
import { useNavigate } from "react-router-dom";
import { toast } from "@/components/ui/sonner";
import { PageHeader } from "@/layouts/PageHeader";
import { api, formatApiError } from "@/lib/api";

type BillingStatus = {
  enforcement_enabled: boolean;
  has_access: boolean;
  plan_key: string | null;
  plan_label: string | null;
  status: string;
  current_period_end: string | null;
  cancel_at_period_end: boolean;
  grace_period_ends_at: string | null;
  usage_limits: Record<string, number> | null;
  usage_limits_configured: boolean;
  subscription_entitled: boolean;
  can_manage: boolean;
  has_subscription: boolean;
};

const plans = [
  { key: "monthly", label: "Monthly", price: "$19.90", unit: "per user / month", detail: "Billed monthly. Includes a 30-day free trial for eligible accounts." },
  { key: "six-month", label: "6-Month", price: "$99.90", unit: "per user / 6 months", detail: "Paid upfront for six months per user. Includes a 30-day free trial for eligible accounts." },
  { key: "yearly", label: "12-Month", price: "$149.99", unit: "per user / 12 months", detail: "Paid upfront for twelve months per user. Includes a 30-day free trial for eligible accounts." },
];

const replaceableStatuses = new Set(["canceled", "incomplete_expired"]);

export default function Billing() {
  const navigate = useNavigate();
  const [status, setStatus] = useState<BillingStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [checkoutSucceeded, setCheckoutSucceeded] = useState(false);
  const [checkoutWaitExpired, setCheckoutWaitExpired] = useState(false);
  const hasManageableSubscription = !!status?.can_manage;
  const subscriptionConfirmed = status?.subscription_entitled === true && status.has_access === true;
  const checkoutPending = (checkoutSucceeded || checkoutWaitExpired) && !subscriptionConfirmed;
  const canChoosePlan = !checkoutPending && (!status?.has_subscription || replaceableStatuses.has(status.status));
  const formattedPeriodEnd = useMemo(() => {
    if (!status?.current_period_end) return null;
    return new Date(status.current_period_end).toLocaleDateString(undefined, { year: "numeric", month: "long", day: "numeric" });
  }, [status?.current_period_end]);

  const refreshStatus = useCallback(async () => {
    const { data } = await api.get<BillingStatus>("/billing/status");
    setStatus(data);
    return data;
  }, []);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    setCheckoutSucceeded(params.get("success") === "1");
    setCheckoutWaitExpired(false);
    if (params.get("checkout") === "cancelled") toast.info("Checkout was canceled. You can choose a plan when you're ready.");
    refreshStatus()
      .catch((error) => toast.error(formatApiError(error)))
      .finally(() => setLoading(false));
    if (params.has("success") || params.has("checkout")) {
      window.history.replaceState({}, "", window.location.pathname);
    }
  }, [refreshStatus]);

  useEffect(() => {
    if (!checkoutSucceeded || subscriptionConfirmed) return;
    const interval = window.setInterval(() => {
      refreshStatus().catch(() => undefined);
    }, 3000);
    const timeout = window.setTimeout(() => {
      setCheckoutSucceeded(false);
      setCheckoutWaitExpired(true);
    }, 45000);
    return () => {
      window.clearInterval(interval);
      window.clearTimeout(timeout);
    };
  }, [checkoutSucceeded, refreshStatus, subscriptionConfirmed]);

  useEffect(() => {
    if (checkoutSucceeded && subscriptionConfirmed) {
      toast.success("Your subscription is active");
      navigate("/dashboard", { replace: true });
    }
  }, [checkoutSucceeded, navigate, subscriptionConfirmed]);

  const startCheckout = async (planKey: string) => {
    setBusy(true);
    try {
      const { data } = await api.post<{ url: string }>("/billing/checkout", { plan_key: planKey });
      window.location.assign(data.url);
    } catch (error) {
      toast.error(formatApiError(error));
    } finally {
      setBusy(false);
    }
  };

  const checkSubscriptionAgain = async () => {
    try {
      const updated = await refreshStatus();
      if (updated.status === "active" || updated.status === "trialing") {
        setCheckoutWaitExpired(false);
        toast.success("Your subscription is active");
        navigate("/dashboard", { replace: true });
      } else {
        toast.info("Stripe has not confirmed the subscription yet. Please check again shortly.");
      }
    } catch (error) {
      toast.error(formatApiError(error));
    }
  };

  const openPortal = async () => {
    setBusy(true);
    try {
      const { data } = await api.post<{ url: string }>("/billing/portal");
      window.location.assign(data.url);
    } catch (error) {
      toast.error(formatApiError(error));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-6" data-testid="billing-page">
      <PageHeader />

      {loading ? (
        <div className="rounded-2xl border border-border bg-surface p-8 text-sm text-muted">Loading billing details…</div>
      ) : (
        <>
          {status?.enforcement_enabled && !status.has_access && !checkoutPending && (
            <div className="rounded-2xl border border-amber-300/40 bg-amber-50 p-5 text-sm text-amber-950" role="status">
              Your company needs an active subscription to use Smady. Choose a plan below or update the payment method in Stripe.
            </div>
          )}
          {checkoutSucceeded && !subscriptionConfirmed && (
            <div className="rounded-2xl border border-primary-200 bg-primary-50 p-5 text-sm text-ink" role="status">
              <RefreshCw className="mr-2 inline h-4 w-4 animate-spin" /> Checkout returned successfully. Waiting for Stripe to confirm the subscription…
            </div>
          )}
          {checkoutWaitExpired && !subscriptionConfirmed && (
            <div className="flex flex-col gap-3 rounded-2xl border border-amber-300/40 bg-amber-50 p-5 text-sm text-amber-950 sm:flex-row sm:items-center sm:justify-between" role="status">
              <span>Stripe has not confirmed this subscription yet. Your plan remains pending; check again shortly.</span>
              <button type="button" onClick={checkSubscriptionAgain} className="min-h-10 rounded-lg border border-amber-700/30 px-3 font-semibold hover:bg-amber-100" data-testid="billing-refresh-status">Refresh status</button>
            </div>
          )}

          <section className="rounded-2xl border border-border bg-surface p-6 shadow-card" aria-labelledby="current-plan-title">
            <div className="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
              <div>
                <h2 id="current-plan-title" className="text-lg font-bold text-ink">Current subscription</h2>
                <p className="mt-2 text-sm text-muted">
                  {checkoutPending
                    ? "Payment returned. Subscription confirmation is pending."
                    : status?.plan_label
                    ? `${status.plan_label} plan · ${status.status.replace(/_/g, " ")}`
                    : status?.enforcement_enabled
                      ? "No active subscription is linked to this account."
                      : "Subscription enforcement is not enabled for this deployment."}
                </p>
                {formattedPeriodEnd && <p className="mt-1 text-sm text-muted">Current period ends {formattedPeriodEnd}{status?.cancel_at_period_end ? " · set to cancel" : ""}</p>}
                {status?.grace_period_ends_at && status.status === "past_due" && (
                  <p className="mt-1 text-sm text-amber-700">Payment grace period ends {new Date(status.grace_period_ends_at).toLocaleDateString()}.</p>
                )}
                {!status?.usage_limits_configured && <p className="mt-2 text-xs text-amber-700">Usage limits are not configured yet. Checkout is unavailable until limits are set.</p>}
              </div>
              {hasManageableSubscription && (
                <button type="button" onClick={openPortal} disabled={busy} className="inline-flex min-h-11 items-center justify-center gap-2 rounded-xl border border-border px-4 text-sm font-semibold text-ink transition hover:border-primary-300 hover:text-primary-700 disabled:opacity-50" data-testid="billing-manage-button">
                  <CreditCard className="h-4 w-4" /> Manage billing in Stripe
                </button>
              )}
              {!status?.enforcement_enabled && <CheckCircle2 className="hidden h-5 w-5 text-emerald-600 sm:block" aria-label="Access enabled" />}
            </div>
          </section>

          {canChoosePlan && (
            <section aria-labelledby="available-plans-title">
              <div className="mb-4">
                <h2 id="available-plans-title" className="text-lg font-bold text-ink">Choose an individual plan</h2>
                <p className="mt-1 text-sm text-muted">Each displayed price and its usage allowance apply to this account only. Stripe confirms the configured price and billing terms before payment.</p>
              </div>
              <div className="grid gap-4 md:grid-cols-3">
                {plans.map((plan) => (
                  <article key={plan.key} className="flex flex-col rounded-2xl border border-border bg-surface p-6 shadow-card" data-testid={`billing-plan-${plan.key}`}>
                    <h3 className="text-base font-bold text-ink">{plan.label}</h3>
                    <p className="mt-5 flex items-baseline gap-2 text-ink">
                      <span className="text-2xl font-extrabold">{plan.price}</span>
                      <span className="text-xs text-muted">{plan.unit}</span>
                    </p>
                    <p className="mt-3 text-sm text-muted">{plan.detail}</p>
                    <button type="button" onClick={() => startCheckout(plan.key)} disabled={busy} className="mt-6 inline-flex min-h-11 items-center justify-center gap-2 rounded-xl bg-primary-600 px-4 text-sm font-semibold text-white transition hover:bg-primary-700 disabled:opacity-50" data-testid={`billing-checkout-${plan.key}`}>
                      Continue to checkout <ArrowRight className="h-4 w-4" />
                    </button>
                  </article>
                ))}
              </div>
            </section>
          )}
        </>
      )}
    </div>
  );
}
