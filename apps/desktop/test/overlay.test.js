"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { createOverlay, sanitize, MAX_TEXT } = require("../src/overlay");

function fakeFs() {
  const writes = [];
  return { writes, writeFileSync: (file, data, opts) => writes.push({ file, data, opts }) };
}

test("overlay: writes JSON next to the sockets, mode 0600, with updated stamp", () => {
  const fs = fakeFs();
  const o = createOverlay({ dir: "/run/user/1000/kotoba", fs, now: () => 42 });
  assert.equal(o.set({ visible: true, text: "Hello.", title: "Book" }), true);
  assert.equal(fs.writes[0].file, "/run/user/1000/kotoba/now-reading.json");
  assert.deepEqual(JSON.parse(fs.writes[0].data), { visible: true, text: "Hello.", title: "Book", prev: "", wordStart: -1, wordEnd: -1, updated: 42 });
  assert.equal(fs.writes[0].opts.mode, 0o600);
});

test("overlay: hide() writes visible:false with empty text", () => {
  const fs = fakeFs();
  createOverlay({ dir: "/d", fs, now: () => 1 }).hide();
  assert.deepEqual(JSON.parse(fs.writes[0].data), { visible: false, text: "", title: "", prev: "", wordStart: -1, wordEnd: -1, updated: 1 });
});

test("overlay: stop() hides for good, though the page reads on", () => {
  const fs = fakeFs();
  const o = createOverlay({ dir: "/d", fs });
  o.stop();
  assert.equal(o.set({ visible: true, text: "Hello.", title: "Book" }), false);
  assert.deepEqual(fs.writes.map((w) => JSON.parse(w.data).visible), [false]);
});

test("overlay: rejects non-objects, coerces bad fields, caps text length", () => {
  const fs = fakeFs();
  const o = createOverlay({ dir: "/d", fs });
  assert.equal(o.set(null), false);
  assert.equal(o.set("x"), false);
  assert.equal(fs.writes.length, 0);
  assert.deepEqual(sanitize({ visible: "yes", text: 5 }), { visible: false, text: "", title: "", prev: "", wordStart: -1, wordEnd: -1 });
  assert.deepEqual(sanitize({ visible: true, text: 5, title: {} }), { visible: true, text: "", title: "", prev: "", wordStart: -1, wordEnd: -1 });
  assert.equal(sanitize({ visible: true, text: "a".repeat(MAX_TEXT + 50), title: "t" }).text.length, MAX_TEXT);
});

test("overlay: prev is capped; word range validated and clamped", () => {
  const ok = sanitize({ visible: true, text: "Hello there.", title: "", prev: "p".repeat(MAX_TEXT + 9), wordStart: 6, wordEnd: 11 });
  assert.equal(ok.prev.length, MAX_TEXT);
  assert.deepEqual([ok.wordStart, ok.wordEnd], [6, 11]);
  for (const [a, b] of [[-1, -1], [6, 99], [5, 5], [7, 3], [1.5, 4], ["1", "3"], [undefined, 4]]) {
    const s = sanitize({ visible: true, text: "Hello there.", wordStart: a, wordEnd: b });
    assert.deepEqual([s.wordStart, s.wordEnd], [-1, -1], JSON.stringify([a, b]));
  }
});

test("overlay: a failing write is swallowed", () => {
  const o = createOverlay({ dir: "/d", fs: { writeFileSync: () => { throw new Error("EACCES"); } } });
  const orig = console.error;
  console.error = () => {};
  try {
    assert.doesNotThrow(() => o.hide());
  } finally {
    console.error = orig;
  }
});
