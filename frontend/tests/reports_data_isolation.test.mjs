import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const reportsSource = readFileSync(new URL("../src/pages/Reports.tsx", import.meta.url), "utf8");

test("authenticated Reports does not import or render mock report datasets", () => {
  assert.doesNotMatch(reportsSource, /@\/mock\/reports/);
  assert.doesNotMatch(reportsSource, /campaignPerformance|funnelData|outreachOverTime|leadsByCountry|leadsByIndustry|meetingConversion/);
  assert.doesNotMatch(reportsSource, /Sample data/);
});

test("empty campaign results render an account-scoped empty state", () => {
  assert.match(reportsSource, /const realCampaigns = Array\.isArray\(analytics\?\.campaign_performance\)[\s\S]*?: \[\];/);
  assert.match(reportsSource, /totalCampaigns === 0[\s\S]*?No campaign records for this account yet\./);
  assert.match(reportsSource, /realByIndustry\.length > 0[\s\S]*?No lead industry data yet\./);
  assert.match(reportsSource, /realByCountry\.length > 0[\s\S]*?No lead country data yet\./);
});

test("analytics failures do not substitute fabricated metrics and can be retried", () => {
  assert.match(reportsSource, /setAnalytics\(null\);\s*setAnalyticsError\(true\);/);
  assert.match(reportsSource, /Account reports could not be loaded\. No sample data is shown\./);
  assert.match(reportsSource, /data-testid="reports-analytics-retry"/);
});
