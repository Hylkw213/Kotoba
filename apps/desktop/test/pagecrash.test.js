"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const { reloadAfterCrash, SOON_MS } = require("../src/pagecrash");

function setup({ answer = true } = {}) {
  const s = { died: 0, reloads: 0, asked: 0, quits: 0, time: 1000, quitting: false, destroyed: false };
  const webContents = Object.assign(new EventEmitter(), { reload: () => s.reloads++ });
  reloadAfterCrash(
    { webContents, isDestroyed: () => s.destroyed },
    { quitting: () => s.quitting, died: () => s.died++, ask: async () => (s.asked++, answer), quit: () => s.quits++, now: () => s.time },
  );
  const crash = async () => {
    webContents.emit("render-process-gone", {}, { reason: "crashed" });
    // After its setImmediate, also when a busy computer lets a timer go first.
    for (let i = 0; i < 3; i++) await new Promise((r) => setImmediate(r));
  };
  return { s, crash };
}

test("pagecrash: a page that died is loaded again", async () => {
  const { s, crash } = setup();
  await crash();
  s.time += SOON_MS;
  await crash();
  assert.deepEqual([s.died, s.reloads, s.asked], [2, 2, 0]);
});

test("pagecrash: one that soon dies again asks first", async () => {
  const { s, crash } = setup();
  await crash();
  await crash();
  assert.deepEqual([s.reloads, s.asked, s.quits], [2, 1, 0]);

  const no = setup({ answer: false });
  await no.crash();
  await no.crash();
  assert.deepEqual([no.s.reloads, no.s.asked, no.s.quits], [1, 1, 1]);
});

test("pagecrash: nothing while quitting or once the window is closed", async () => {
  for (const key of ["quitting", "destroyed"]) {
    const { s, crash } = setup();
    s[key] = true;
    await crash();
    assert.deepEqual([s.reloads, s.asked], [0, 0]);
  }
});

test("pagecrash: the app window uses it", () => {
  const main = require("node:fs").readFileSync(require("node:path").join(__dirname, "..", "main.js"), "utf8");
  assert.match(main, /reloadAfterCrash\(win, \{/);
});
