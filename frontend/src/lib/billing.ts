import { api } from "@/lib/api";

export const CHECKOUT_PLAN_IDS = ["monthly", "six-month", "yearly"] as const;
export type CheckoutPlanId = (typeof CHECKOUT_PLAN_IDS)[number];

export function isCheckoutPlanId(value: string | null | undefined): value is CheckoutPlanId {
  return CHECKOUT_PLAN_IDS.some((planId) => planId === value);
}

export async function createCheckoutUrl(planId: CheckoutPlanId): Promise<string> {
  const { data } = await api.post<{ url?: unknown }>("/billing/checkout", { plan_key: planId });
  if (typeof data?.url !== "string" || !data.url) {
    throw new Error("The checkout service did not return a Checkout URL. Please try again.");
  }

  const checkoutUrl = new URL(data.url);
  if (checkoutUrl.protocol !== "https:") {
    throw new Error("The checkout service returned an invalid secure URL. Please contact support.");
  }
  return checkoutUrl.toString();
}
