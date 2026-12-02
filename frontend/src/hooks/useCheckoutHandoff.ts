import { useCallback, useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { toast } from "@/components/ui/sonner";
import { formatApiError } from "@/lib/api";
import { createCheckoutUrl, isCheckoutPlanId } from "@/lib/billing";

export function useCheckoutHandoff(isAuthenticated: boolean) {
  const [searchParams] = useSearchParams();
  const requestedPlanValue = searchParams.get("plan");
  const planId = isCheckoutPlanId(requestedPlanValue) ? requestedPlanValue : null;
  const [error, setError] = useState<string | null>(null);
  const [isStarting, setIsStarting] = useState(false);
  const attemptedPlan = useRef<string | null>(null);

  const startCheckout = useCallback(async () => {
    if (!isAuthenticated || !planId || attemptedPlan.current === planId) return;
    attemptedPlan.current = planId;
    setError(null);
    setIsStarting(true);
    try {
      const checkoutUrl = await createCheckoutUrl(planId);
      window.location.assign(checkoutUrl);
    } catch (checkoutError) {
      attemptedPlan.current = null;
      const message = formatApiError(checkoutError);
      setError(message);
      toast.error(`We couldn't start Stripe Checkout. ${message}`);
    } finally {
      setIsStarting(false);
    }
  }, [isAuthenticated, planId]);

  useEffect(() => {
    if (isAuthenticated && planId) void startCheckout();
  }, [isAuthenticated, planId, startCheckout]);

  const retryCheckout = useCallback(() => {
    attemptedPlan.current = null;
    setError(null);
    void startCheckout();
  }, [startCheckout]);

  return { planId, error, isStarting, retryCheckout };
}
