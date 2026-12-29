export function classifyBillingResponse(data) {
  if (data?.has_access === true) return "allowed";
  if (data?.has_access === false) return "restricted";
  return "error";
}

export function isBillingAccessExemptPath(pathname) {
  return pathname === "/billing" || pathname === "/profile";
}

export function getAppShellDecision({ authLoading, isAuthenticated, billingStatus, isAccessExempt }) {
  if (authLoading) return "loading";
  if (!isAuthenticated) return "login";
  if (isAccessExempt) return "content";
  if (billingStatus === "allowed") return "content";
  if (billingStatus === "restricted") return "billing";
  if (billingStatus === "error") return "verification-error";
  return "loading";
}
