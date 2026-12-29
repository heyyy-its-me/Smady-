import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const proposalsPage = readFileSync(new URL("../src/pages/Proposals.tsx", import.meta.url), "utf8");
const appDataContext = readFileSync(new URL("../src/context/AppDataContext.tsx", import.meta.url), "utf8");

test("proposal generation reuses a stable request id until the request succeeds", () => {
  assert.match(proposalsPage, /requestIdRef\.current \|\|= crypto\.randomUUID\(\)/);
  assert.match(proposalsPage, /request_id: requestIdRef\.current/);
  assert.match(proposalsPage, /if \(submitted\) \{\s*requestIdRef\.current = null;/);
});

test("idempotent generation responses replace the same proposal instead of duplicating it in UI state", () => {
  assert.match(
    appDataContext,
    /setProposals\(\(prev\) => \[proposal, \.\.\.prev\.filter\(\(existing\) => String\(existing\.id\) !== String\(proposal\.id\)\)\]\)/,
  );
});
