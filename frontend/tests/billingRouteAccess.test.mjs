import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import {
  classifyBillingResponse,
  getAppShellDecision,
  isBillingAccessExemptPath,
} from "../src/lib/billingRouteAccess.mjs";

const appSource = readFileSync(new URL("../src/App.tsx", import.meta.url), "utf8");
const vercelConfig = JSON.parse(readFileSync(new URL("../vercel.json", import.meta.url), "utf8"));

function decision({ isAuthenticated = true, billingStatus = "allowed", isAccessExempt = false } = {}) {
  return getAppShellDecision({
    authLoading: false,
    isAuthenticated,
    billingStatus,
    isAccessExempt,
  });
}

test("all protected module paths are registered for direct navigation and refresh", () => {
  for (const path of ["dashboard", "icp", "leads", "outreach", "meetings", "proposals", "reports"]) {
    assert.match(appSource, new RegExp(`<Route path=\"/${path}\"`), `${path} route should exist`);
  }

  assert.ok(
    vercelConfig.rewrites.some((rewrite) => rewrite.source === "/((?!api/).*)" && rewrite.destination === "/index.html"),
    "Vercel should serve the SPA for direct module URLs and refreshes",
  );
});

test("a verified free-plan account remains allowed when enforcement is disabled", () => {
  assert.equal(classifyBillingResponse({ has_access: true, enforcement_enabled: false }), "allowed");
  assert.equal(decision({ billingStatus: "allowed" }), "content");
});

test("verified active paid access opens modules, while confirmed denial goes to Billing", () => {
  assert.equal(classifyBillingResponse({ has_access: true, status: "active" }), "allowed");
  assert.equal(decision({ billingStatus: "allowed" }), "content");
  assert.equal(classifyBillingResponse({ has_access: false, status: "inactive" }), "restricted");
  assert.equal(decision({ billingStatus: "restricted" }), "billing");
});

test("access-check failures or malformed responses fail closed without misrouting to Billing", () => {
  assert.equal(classifyBillingResponse({}), "error");
  assert.equal(classifyBillingResponse({ has_access: "true" }), "error");
  assert.equal(decision({ billingStatus: "error" }), "verification-error");
  assert.equal(decision({ billingStatus: "loading" }), "loading");
});

test("unauthenticated users go to login and billing/profile stay reachable", () => {
  assert.equal(decision({ isAuthenticated: false }), "login");
  assert.equal(isBillingAccessExemptPath("/billing"), true);
  assert.equal(isBillingAccessExemptPath("/profile"), true);
  assert.equal(isBillingAccessExemptPath("/reports"), false);
  assert.equal(decision({ billingStatus: "restricted", isAccessExempt: true }), "content");
});
