const { test } = require("node:test");
const assert = require("node:assert/strict");
const { reallyOnline } = require("../src/online");

const refused = async () => {
  throw new TypeError("fetch failed");
};

test("online: Chromium's yes is enough, nothing is asked", async () => {
  let asked = 0;
  assert.equal(await reallyOnline({ isOnline: () => true, fetches: [async () => asked++] }), true);
  assert.equal(asked, 0);
});

test("online: Chromium says offline, but one server answers one way: online", async () => {
  const one = async (url) => {
    if (!url.includes("huggingface")) throw new TypeError("fetch failed");
    return { ok: false, status: 503 };
  };
  assert.equal(await reallyOnline({ isOnline: () => false, fetches: [refused, one] }), true);
});

test("online: no server answers: offline, at once", async () => {
  const start = Date.now();
  assert.equal(await reallyOnline({ isOnline: () => false, fetches: [refused, refused] }), false);
  assert.ok(Date.now() - start < 1000);
});

test("online: servers that never answer count as offline after the timeout", async () => {
  const signals = [];
  const hangs = (_url, { signal }) => {
    signals.push(signal);
    return new Promise(() => {});
  };
  assert.equal(await reallyOnline({ isOnline: () => false, fetches: [hangs], timeoutMs: 50 }), false);
  assert.ok(signals.every((s) => s.aborted));
});
