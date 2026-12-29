export type BillingStatus = "loading" | "allowed" | "restricted" | "error";

export function classifyBillingResponse(data: unknown): Exclude<BillingStatus, "loading">;
export function isBillingAccessExemptPath(pathname: string): boolean;
export function getAppShellDecision(options: {
  authLoading: boolean;
  isAuthenticated: boolean;
  billingStatus: BillingStatus;
  isAccessExempt: boolean;
}): "loading" | "login" | "content" | "billing" | "verification-error";
