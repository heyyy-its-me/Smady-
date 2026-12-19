import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { buildLeadLocationPayload, findUniqueExactLocationOption } from "../frontend/src/lib/leadLocationPayload.mjs";

const workflow = JSON.parse(readFileSync(new URL("../n8n_workflows/Lead Management V2 with Google Maps (sanitized).json", import.meta.url), "utf8"));
const parseNode = workflow.nodes.find((entry) => entry.name === "Parse ICP Payload");
const parseIcp = new Function("$input", parseNode.parameters.jsCode);
const node = workflow.nodes.find((entry) => entry.name === "Prepare Google Maps Params");
const prep = new Function("$", node.parameters.jsCode);
const linkedinNode = workflow.nodes.find((entry) => entry.name === "Prepare Search Parameters");
const prepareLinkedIn = new Function("$", linkedinNode.parameters.jsCode);

const country = (name, code, geonameId) => ({ name, code, geonameId });
const cityOption = (name, countryRow, geonameId, adminCode1 = "") => {
  const city = { name, countryCode: countryRow.code, geonameId, adminCode1 };
  return { label: `${name} · ${countryRow.name}`, key: String(geonameId), city, country: countryRow };
};
const frontendPayload = (countryRows, selectedCityOptions = []) => buildLeadLocationPayload({
  selectedCountries: countryRows.map((row) => row.name),
  selectedCountryRows: countryRows,
  selectedCities: selectedCityOptions.map((option) => option.label),
  cityOptions: selectedCityOptions,
});

test("country and city payloads retain correct country associations", () => {
  const cases = [
    [country("India", "IN", 1269750), cityOption("Hyderabad", country("India", "IN", 1269750), 1269843)],
    [country("United Arab Emirates", "AE", 290557), cityOption("Dubai", country("United Arab Emirates", "AE", 290557), 292223)],
    [country("Canada", "CA", 6251999), cityOption("Toronto", country("Canada", "CA", 6251999), 6167865)],
    [country("United States", "US", 6252001), cityOption("New York", country("United States", "US", 6252001), 5128581)],
  ];

  for (const [countryRow, city] of cases) {
    const payload = frontendPayload([countryRow], [city]);
    assert.deepEqual(payload.countries, [countryRow.name]);
    assert.deepEqual(payload.cities, [city.city.name]);
    assert.deepEqual(payload.states, []);
    assert.deepEqual(payload.locationSelections, [{
      countryCode: countryRow.code,
      countryName: countryRow.name,
      cityId: city.city.geonameId,
      cityName: city.city.name,
    }]);
  }
});

test("typed exact city query commits on blur and serializes into the generate request", () => {
  const cases = [
    [country("United Arab Emirates", "AE", 290557), cityOption("Dubai", country("United Arab Emirates", "AE", 290557), 292223)],
    [country("India", "IN", 1269750), cityOption("Hyderabad", country("India", "IN", 1269750), 1269843)],
    [country("Canada", "CA", 6251999), cityOption("Toronto", country("Canada", "CA", 6251999), 6167865)],
  ];

  for (const [countryRow, city] of cases) {
    // Reproduces the screenshot: visible input text is not yet a selected value.
    const uncommitted = frontendPayload([countryRow], []);
    assert.deepEqual(uncommitted.cities, []);
    assert.deepEqual(uncommitted.locationSelections, [{ countryCode: countryRow.code, countryName: countryRow.name }]);

    // Blur caused by clicking Generate commits a unique exact suggestion before submit.
    const committedLabel = findUniqueExactLocationOption([city.label], city.city.name);
    assert.equal(committedLabel, city.label);
    const requestPayload = frontendPayload([countryRow], [city]);
    assert.deepEqual(requestPayload.cities, [city.city.name]);
    assert.deepEqual(requestPayload.locationSelections, [{
      countryCode: countryRow.code,
      countryName: countryRow.name,
      cityId: city.city.geonameId,
      cityName: city.city.name,
    }]);
  }

  assert.equal(findUniqueExactLocationOption(["Dubai · UAE", "Dubai · Canada"], "Dubai"), null);
});

test("multiple countries and cities serialize every city under its country", () => {
  const india = country("India", "IN", 1269750);
  const canada = country("Canada", "CA", 6251999);
  const hyderabad = cityOption("Hyderabad", india, 1269843);
  const toronto = cityOption("Toronto", canada, 6167865);
  const mumbai = cityOption("Mumbai", india, 1275339);
  const payload = frontendPayload([india, canada], [hyderabad, toronto, mumbai]);

  assert.deepEqual(payload.cities, ["Hyderabad", "Toronto", "Mumbai"]);
  assert.deepEqual(payload.locationSelections.map(({ countryCode, cityName }) => [countryCode, cityName]), [
    ["IN", "Hyderabad"], ["IN", "Mumbai"], ["CA", "Toronto"],
  ]);
  const maps = runMaps({
    countries: payload.countries,
    cities: payload.cities,
    locationSelections: payload.locationSelections,
  });
  assert.equal(maps.gmaps_input.searchStringsArray.length, 3);
  assert.ok(maps.gmaps_input.searchStringsArray.some((query) => /Hyderabad, India/.test(query)));
  assert.ok(maps.gmaps_input.searchStringsArray.some((query) => /Toronto, Canada/.test(query)));
  assert.ok(maps.gmaps_input.searchStringsArray.some((query) => /Mumbai, India/.test(query)));
});

test("country-only search and Global preserve their expected scopes", () => {
  const canada = country("Canada", "CA", 6251999);
  const countryOnly = frontendPayload([canada]);
  assert.deepEqual(countryOnly.cities, []);
  assert.deepEqual(countryOnly.locationSelections, [{ countryCode: "CA", countryName: "Canada" }]);
  const countryOnlyMaps = runMaps({
    countries: countryOnly.countries,
    locationSelections: countryOnly.locationSelections,
  });
  assert.equal(countryOnlyMaps._gmaps_eligible, true);
  assert.equal(countryOnlyMaps.gmaps_input.countryCode, "ca");
  assert.equal("city" in countryOnlyMaps.gmaps_input, false);

  const global = buildLeadLocationPayload({
    selectedCountries: ["Global (all countries)"],
    selectedCountryRows: [],
    selectedCities: [],
    cityOptions: [],
  });
  assert.deepEqual(global.countries, ["Global"]);
  assert.deepEqual(global.cities, []);
  assert.deepEqual(global.locationSelections, [{ countryCode: "GLOBAL", countryName: "Global" }]);
  const maps = runMaps({ countries: global.countries, locationSelections: global.locationSelections });
  assert.equal(maps._gmaps_eligible, true);
  assert.deepEqual(maps.gmaps_input.searchStringsArray, ["hospitals"]);
  assert.equal("countryCode" in maps.gmaps_input, false);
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

function runLinkedInAll(body) {
  const parsed = parseIcp({ item: { json: { body } } });
  const $ = () => ({ first: () => ({ json: parsed }) });
  return prepareLinkedIn($).map((row) => row.json);
}

function runLinkedIn(body) {
  return runLinkedInAll(body)[0];
}

test("India country and city reach supported Google Maps fields", () => {
  const result = runMaps({
    countries: ["India"], cities: ["Hyderabad"],
    selections: [{ countryCode: "IN", countryName: "India", cityId: 1269843, cityName: "Hyderabad" }],
  });
  assert.deepEqual(result.gmaps_input.searchStringsArray, ["hospitals"]);
  assert.equal(result.gmaps_input.countryCode, "in");
  assert.equal("state" in result.gmaps_input, false);
  assert.equal(result.gmaps_input.city, "Hyderabad");
  assert.equal("queries" in result.gmaps_input, false);
});

test("India multi-city Google Maps input preserves both country-qualified searches", () => {
  const result = runMaps({
    countries: ["India"],
    cities: ["Bengaluru", "Hyderabad"],
    selections: [
      { countryCode: "IN", countryName: "India", cityId: 1277333, cityName: "Bengaluru" },
      { countryCode: "IN", countryName: "India", cityId: 1269843, cityName: "Hyderabad" },
    ],
  });
  assert.deepEqual(result.gmaps_input.searchStringsArray, [
    "hospitals in Bengaluru, India", "hospitals in Hyderabad, India",
  ]);
  assert.equal("city" in result.gmaps_input, false);
  assert.equal("countryCode" in result.gmaps_input, false);
});

test("UAE multi-city searches retain each city and country association", () => {
  const result = runMaps({
    countries: ["United Arab Emirates"],
    cities: ["Dubai", "Abu Dhabi", "Sharjah"],
    selections: [
      { countryCode: "AE", countryName: "United Arab Emirates", cityId: 292223, cityName: "Dubai" },
      { countryCode: "AE", countryName: "United Arab Emirates", cityId: 292968, cityName: "Abu Dhabi" },
      { countryCode: "AE", countryName: "United Arab Emirates", cityId: 292672, cityName: "Sharjah" },
    ],
  });
  assert.equal(result.gmaps_input.searchStringsArray.length, 3);
  assert.match(result.gmaps_input.searchStringsArray[0], /Dubai, United Arab Emirates/);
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

  const prepared = runLinkedIn({
    leadSource: "linkedin",
    countries: ["India"],
    cities: ["Bengaluru", "Hyderabad"],
    locationSelections: [
      { countryCode: "IN", countryName: "India", cityName: "Bengaluru", cityId: 1277333 },
      { countryCode: "IN", countryName: "India", cityName: "Hyderabad", cityId: 1269843 },
    ],
    industries: ["Healthcare"],
    subIndustries: ["Hospitals"],
  });
  assert.deepEqual(prepared.pipelineInput.personLocationCountryIncludes, ["India"]);
  assert.deepEqual(prepared.pipelineInput.personLocationCityIncludes, ["Bengaluru", "Hyderabad"]);
  assert.deepEqual(prepared.codeCrafterInput.contact_location, ["india"]);
  assert.deepEqual(prepared.codeCrafterInput.contact_city, ["Bengaluru", "Hyderabad"]);

  const multiCountry = runLinkedInAll({
    leadSource: "linkedin",
    countries: ["Canada", "United Arab Emirates"],
    cities: ["Toronto", "Dubai"],
    industries: ["Healthcare"],
    subIndustries: ["Hospitals"],
    locationSelections: [
      { countryCode: "CA", countryName: "Canada", cityName: "Toronto", cityId: 6167865 },
      { countryCode: "AE", countryName: "United Arab Emirates", cityName: "Dubai", cityId: 292223 },
    ],
  });
  assert.deepEqual(multiCountry.map((row) => row.pipelineInput.personLocationCountryIncludes), [["Canada"], ["United Arab Emirates"]]);
  assert.deepEqual(multiCountry.map((row) => row.pipelineInput.personLocationCityIncludes), [["Toronto"], ["Dubai"]]);
  assert.deepEqual(multiCountry.map((row) => row.codeCrafterInput.contact_location), [["canada", "united arab emirates"], ["canada", "united arab emirates"]]);
  assert.deepEqual(multiCountry.map((row) => row.codeCrafterInput.contact_city), [["Toronto", "Dubai"], ["Toronto", "Dubai"]]);

  const countryOnly = runLinkedIn({
    leadSource: "linkedin",
    countries: ["Canada"],
    cities: [],
    industries: ["Healthcare"],
    subIndustries: ["Hospitals"],
  });
  assert.deepEqual(countryOnly.pipelineInput.personLocationCountryIncludes, ["Canada"]);
  assert.equal("personLocationCityIncludes" in countryOnly.pipelineInput, false);
  assert.deepEqual(countryOnly.codeCrafterInput.contact_location, ["canada"]);
  assert.equal("contact_city" in countryOnly.codeCrafterInput, false);
});
