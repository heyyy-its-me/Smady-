import test from "node:test";
import assert from "node:assert/strict";
import { resolveLocationCountries } from "../frontend/src/lib/leadLocationPayload.mjs";
import { LEAD_COUNTRIES } from "../frontend/src/lib/countries.ts";

const fallbackCountries = LEAD_COUNTRIES;
const globalLabel = "Global (all countries)";

test("country list remains available when GeoNames request fails", async () => {
  const result = await resolveLocationCountries(async () => {
    throw new Error("401 Unauthorized");
  }, fallbackCountries, globalLabel);

  assert.equal(result.dynamicAvailable, false);
  assert.deepEqual(result.countries, []);
  assert.ok(result.options.includes(globalLabel));
  for (const country of fallbackCountries) assert.ok(result.options.includes(country));
});

test("country list remains available when GeoNames returns an empty response", async () => {
  const result = await resolveLocationCountries(async () => ({ countries: [] }), fallbackCountries, globalLabel);

  assert.equal(result.dynamicAvailable, false);
  for (const country of fallbackCountries) assert.ok(result.options.includes(country));
});

test("successful GeoNames countries are merged with all fallback countries", async () => {
  const dynamicCountries = [
    { name: "India", code: "IN", geonameId: 1269750 },
    { name: "United Arab Emirates", code: "AE", geonameId: 290557 },
    { name: "New Zealand", code: "NZ", geonameId: 2186224 },
  ];
  const result = await resolveLocationCountries(async () => ({ countries: dynamicCountries }), fallbackCountries, globalLabel);

  assert.equal(result.dynamicAvailable, true);
  assert.equal(result.countries.length, 3);
  assert.ok(result.options.includes("Canada"));
  assert.ok(result.options.includes("India"));
  assert.ok(result.options.includes("United Arab Emirates"));
  assert.ok(result.options.includes("New Zealand"));
  assert.equal(result.options.filter((name) => name === "India").length, 1);
});
