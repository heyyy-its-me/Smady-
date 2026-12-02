import { api } from "@/lib/api";

export const CHECKOUT_PLAN_IDS = ["monthly", "six-month", "yearly"] as const;
export type CheckoutPlanId = (typeof CHECKOUT_PLAN_IDS)[number];

export function isCheckoutPlanId(value: string | null | undefined): value is CheckoutPlanId {
  return CHECKOUT_PLAN_IDS.some((planId) => planId === value);
}

export async function createCheckoutUrl(planId: CheckoutPlanId): Promise<string> {
  const { data } = await api.post<{ checkout_url?: unknown }>("/billing/checkout-session", { plan_id: planId });
  if (typeof data?.checkout_url !== "string" || !data.checkout_url) {
    throw new Error("The checkout service did not return a Checkout URL. Please try again.");
  }

  const checkoutUrl = new URL(data.checkout_url);
  if (checkoutUrl.protocol !== "https:") {
    throw new Error("The checkout service returned an invalid secure URL. Please contact support.");
  }
  return checkoutUrl.toString();
}
