"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { devToolsAllowed } = require("../src/devtools");

test("devtools: release without env -> disabled", () => {
  assert.equal(devToolsAllowed({ dev: false, env: {} }), false);
});
test("devtools: dev -> enabled", () => {
  assert.equal(devToolsAllowed({ dev: true, env: {} }), true);
});
test("devtools: KOTOBA_DEVTOOLS=1 enables in release", () => {
  assert.equal(devToolsAllowed({ dev: false, env: { KOTOBA_DEVTOOLS: "1" } }), true);
});
test("devtools: only the exact value 1 counts", () => {
  assert.equal(devToolsAllowed({ dev: false, env: { KOTOBA_DEVTOOLS: "0" } }), false);
  assert.equal(devToolsAllowed({ dev: false, env: { KOTOBA_DEVTOOLS: "true" } }), false);
});
