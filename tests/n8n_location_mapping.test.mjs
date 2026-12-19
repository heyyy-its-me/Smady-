import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { buildLeadLocationPayload } from "../frontend/src/lib/leadLocationPayload.mjs";

const workflow = JSON.parse(readFileSync(new URL("../n8n_workflows/Lead Management V2 with Google Maps (sanitized).json", import.meta.url), "utf8"));
const parseNode = workflow.nodes.find((entry) => entry.name === "Parse ICP Payload");
const parseIcp = new Function("$input", parseNode.parameters.jsCode);
const node = workflow.nodes.find((entry) => entry.name === "Prepare Google Maps Params");
const prep = new Function("$", node.parameters.jsCode);

test("frontend location selection serializes UAE city paths with country and region metadata", () => {
  const country = { name: "United Arab Emirates", code: "AE", geonameId: 290557 };
  const region = { name: "Abu Dhabi", code: "01", geonameId: 292968, countryCode: "AE" };
  const city = { name: "Abu Dhabi", geonameId: 292968, countryCode: "AE", adminCode1: "01" };
  const regionOption = { label: "Abu Dhabi · United Arab Emirates", key: "AE:01", region, country };
  const cityOption = { label: "Abu Dhabi · Abu Dhabi, United Arab Emirates", key: "292968", city, region, country };
  const payload = buildLeadLocationPayload({
    selectedCountries: [country.name], selectedCountryRows: [country],
    selectedRegions: [regionOption.label], regionOptions: [regionOption],
    selectedCities: [cityOption.label], cityOptions: [cityOption],
  });
  assert.deepEqual(payload.countries, ["United Arab Emirates"]);
  assert.deepEqual(payload.states, ["Abu Dhabi"]);
  assert.deepEqual(payload.cities, ["Abu Dhabi"]);
  assert.equal(payload.locationSelections[0].countryCode, "AE");
  assert.equal(payload.locationSelections[0].regionCode, "01");
  const mapped = runMaps({ ...payload, leadSource: "google_maps" });
  assert.equal(mapped.gmaps_input.countryCode, "ae");
  assert.equal(mapped.gmaps_input.state, "Abu Dhabi");
  assert.equal(mapped.gmaps_input.city, "Abu Dhabi");
});

function runMaps({ countries = [], states = [], cities = [], selections = [], locationSelections, leadSource = "google_maps" } = {}) {
  const body = {
    leadSource, countries, states, cities,
    locationSelections: locationSelections || selections,
    industries: ["Healthcare"], subIndustries: ["Hospitals"],
  };
  const parsed = parseIcp({ item: { json: { body } } });
  const $ = (name) => ({ first: () => ({ json: name === "Parse ICP Payload" ? parsed : { body } }) });
  return prep($)[0].json;
}

test("India state and city reach supported Google Maps fields", () => {
  const result = runMaps({
    countries: ["India"], states: ["Telangana"], cities: ["Hyderabad"],
    selections: [{ countryCode: "IN", countryName: "India", regionCode: "TG", regionName: "Telangana", cityId: 1269843, cityName: "Hyderabad" }],
  });
  assert.deepEqual(result.gmaps_input.searchStringsArray, ["hospitals"]);
  assert.equal(result.gmaps_input.countryCode, "in");
  assert.equal(result.gmaps_input.state, "Telangana");
  assert.equal(result.gmaps_input.city, "Hyderabad");
  assert.equal("queries" in result.gmaps_input, false);
});

test("UAE multi-city searches retain each city and region without a false single-country scope", () => {
  const result = runMaps({
    countries: ["United Arab Emirates"],
    states: ["Dubai", "Abu Dhabi", "Sharjah"],
    cities: ["Dubai", "Abu Dhabi", "Sharjah"],
    selections: [
      { countryCode: "AE", countryName: "United Arab Emirates", regionCode: "03", regionName: "Dubai", cityId: 292223, cityName: "Dubai" },
      { countryCode: "AE", countryName: "United Arab Emirates", regionCode: "01", regionName: "Abu Dhabi", cityId: 292968, cityName: "Abu Dhabi" },
      { countryCode: "AE", countryName: "United Arab Emirates", regionCode: "06", regionName: "Sharjah", cityId: 292672, cityName: "Sharjah" },
    ],
  });
  assert.equal(result.gmaps_input.searchStringsArray.length, 3);
  assert.match(result.gmaps_input.searchStringsArray[0], /Dubai, Dubai, United Arab Emirates/);
  assert.equal("city" in result.gmaps_input, false);
  assert.equal("state" in result.gmaps_input, false);
});

test("empty location remains unrestricted and never defaults to Canada", () => {
  const result = runMaps();
  assert.deepEqual(result.gmaps_input.searchStringsArray, ["hospitals"]);
  assert.equal("countryCode" in result.gmaps_input, false);
  assert.equal("state" in result.gmaps_input, false);
  assert.equal("city" in result.gmaps_input, false);
});

test("city-specific LinkedIn route points to the PipelineLabs city actor", () => {
  assert.equal(workflow.active, false);
  const route = workflow.nodes.find((entry) => entry.name === "IF: City-Specific ICP?");
  const usesCity = route.parameters.conditions.conditions[0].operator.operation === "true";
  assert.equal(usesCity, true);
  assert.equal(workflow.connections[route.name].main[0][0].node, "Start Leads Finder (City)");
  assert.match(workflow.nodes.find((entry) => entry.name === "Start Leads Finder (City)").parameters.url, /pipelinelabs~/);
});

test("LinkedIn actor payloads retain country, state, and city-specific field names", () => {
  const prep = workflow.nodes.find((entry) => entry.name === "Prepare Search Parameters").parameters.jsCode;
  for (const field of ["personLocationCountryIncludes", "personLocationStateIncludes", "personLocationCityIncludes", "contact_location", "contact_city"]) {
    assert.ok(prep.includes(field), `missing actor location field ${field}`);
  }
  const parse = workflow.nodes.find((entry) => entry.name === "Parse ICP Payload").parameters.jsCode;
  assert.match(parse, /priority_states:\s*toStringList\(body\.states, body\.state\)/);
  assert.doesNotMatch(parse, /toStringList\(body\.countries[^\n]*\)\s*\|\|\s*'Canada'/);
});
