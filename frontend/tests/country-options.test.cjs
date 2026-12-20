const assert = require("node:assert/strict");
const fs = require("node:fs");
const Module = require("node:module");
const path = require("node:path");
const test = require("node:test");
const ts = require("typescript");

function loadTypeScript(relativePath) {
  const filename = path.resolve(__dirname, "..", "src", "lib", relativePath);
  const source = fs.readFileSync(filename, "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText;
  const loaded = new Module(filename, module);
  loaded.filename = filename;
  loaded.paths = Module._nodeModulePaths(path.dirname(filename));
  loaded._compile(compiled, filename);
  return loaded.exports;
}

const { LEAD_COUNTRIES, LEAD_COUNTRY_SEARCH_ALIASES } = loadTypeScript("countries.ts");
const { matchesOptionSearch } = loadTypeScript("multiSelectSearch.ts");
const { buildIcpCountryPayload } = loadTypeScript("icpCountries.ts");

test("ICP country options include UAE and save its exact display name", () => {
  assert.ok(LEAD_COUNTRIES.includes("United Arab Emirates"));
  assert.deepEqual(buildIcpCountryPayload(["United Arab Emirates"]), {
    countries: ["United Arab Emirates"],
  });
});

test("Lead country options include the full country set and United Arab Emirates", () => {
  assert.equal(LEAD_COUNTRIES.length, 220);
  assert.equal(new Set(LEAD_COUNTRIES).size, 220);
  assert.deepEqual(LEAD_COUNTRIES.slice(0, 3), ["United States", "India", "United Kingdom"]);
  assert.equal(LEAD_COUNTRIES.at(-1), "Vatican City");
  assert.ok(LEAD_COUNTRIES.includes("United Arab Emirates"));
  assert.ok(LEAD_COUNTRIES.includes("India"));
  assert.ok(LEAD_COUNTRIES.includes("Canada"));
  assert.ok(LEAD_COUNTRIES.includes("United States"));
});

test("UAE and full-name searches resolve to the canonical United Arab Emirates option", () => {
  const canonical = "United Arab Emirates";
  const aliases = LEAD_COUNTRY_SEARCH_ALIASES[canonical];
  for (const query of ["UAE", "United Arab Emirates", "United Arab Emirates (UAE)"]) {
    assert.equal(matchesOptionSearch(canonical, query, aliases), true, `${query} should match`);
  }
  assert.equal(matchesOptionSearch(canonical, "unapproved country", aliases), false);
});
