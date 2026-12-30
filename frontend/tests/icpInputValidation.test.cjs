const assert = require("node:assert/strict");
const fs = require("node:fs");
const Module = require("node:module");
const path = require("node:path");
const test = require("node:test");
const ts = require("typescript");

const filename = path.resolve(__dirname, "../src/lib/icpInputValidation.ts");
const compiled = ts.transpileModule(fs.readFileSync(filename, "utf8"), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText;
const loaded = new Module(filename, module);
loaded.filename = filename;
loaded.paths = Module._nodeModulePaths(path.dirname(filename));
loaded._compile(compiled, filename);
const { calculateIcpCompleteness, isSubstantiveIcpDescription, validateIcpDescriptions } = loaded.exports;

test("vague ICP descriptions are rejected while specific product and company context passes", () => {
  assert.equal(isSubstantiveIcpDescription("We sell things"), false);
  assert.match(validateIcpDescriptions("We sell things", "We are a company"), /specific words/);
  assert.equal(
    validateIcpDescriptions(
      "Inventory software tracks stock and automates reorder alerts for independent retailers.",
      "We serve independent retailers across North America with a small product team.",
    ),
    null,
  );
});

test("vague descriptions do not inflate the profile completeness score", () => {
  const score = calculateIcpCompleteness({
    productName: "StockPilot",
    productDescription: "We sell things",
    companyName: "Northwind Tools",
    companyDetails: "We are a company",
    targetIndustryCount: 1,
    subIndustryCount: 1,
    countryCount: 1,
  });
  assert.equal(score, 71);
  assert.ok(score < 100);
});

test("ICP submit runs substantive-input validation before starting generation", () => {
  const source = fs.readFileSync(path.resolve(__dirname, "../src/pages/ICPEngine.tsx"), "utf8");
  assert.match(source, /validateIcpDescriptions\(form\.productDescription, form\.companyDetails\)/);
  assert.match(source, /if \(descriptionError\)\s*\{\s*toast\.error\(descriptionError\);\s*return;/);
});
