"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { planStart } = require("../src/startplan");

const plan = (wanted, there, more = {}) => planStart({ wanted, ready: (f) => there.includes(f), modelsReady: true, platform: "linux", ...more });

test("start plan: with everything there, nothing is left for later", () => {
  for (const flavor of ["cpu", "rocm", "cuda"]) {
    assert.deepEqual(plan(flavor, [flavor]), { flavor, cardLater: false, needRuntime: false, needModels: false, behindWindow: false });
  }
});

test("start plan: a card whose runtime isn't there never holds up a start", () => {
  // An update that needs other packages: nothing fits any more.
  assert.deepEqual(plan("rocm", []), { flavor: "cpu", cardLater: true, needRuntime: true, needModels: false, behindWindow: true });
  // The CPU's is there: everything works at once.
  assert.deepEqual(plan("cuda", ["cpu"]), { flavor: "cpu", cardLater: true, needRuntime: false, needModels: false, behindWindow: false });
});

test("start plan: a card that needs something of the user first leaves the work to the CPU", () => {
  assert.equal(plan("rocm-no-access", ["cpu"], { blocked: true }).flavor, "cpu");
  assert.equal(plan("rocm", ["cpu", "rocm"], { blocked: true }).cardLater, true);
});

test("start plan: a new user gets the voice and the text models behind the window", () => {
  assert.deepEqual(plan("cpu", [], { modelsReady: false }), { flavor: "cpu", cardLater: false, needRuntime: true, needModels: true, behindWindow: true });
  assert.equal(plan("cpu", ["cpu"], { modelsReady: false }).behindWindow, true);
});

test("start plan: KOTOBA_FLAVOR gets that flavor, and Windows installs before the window can be used", () => {
  assert.deepEqual(plan("rocm", ["cpu"], { forced: true }), { flavor: "rocm", cardLater: false, needRuntime: true, needModels: false, behindWindow: true });
  assert.equal(plan("cpu", [], { platform: "win32" }).behindWindow, false);
  assert.equal(plan("cpu", [], { reload: true }).behindWindow, false);
});
