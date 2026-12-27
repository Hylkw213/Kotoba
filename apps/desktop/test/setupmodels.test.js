"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { trackModels, MODELS_BYTES } = require("../src/setupmodels");

test("setup models: the bar follows the files on disk, from where the runtime left it", async () => {
  const seen = [];
  let bytes = 0;
  let t = 0;
  const result = await trackModels({
    modelsDir: "/m",
    from: 0.4,
    resumed: true,
    pollMs: 1,
    now: () => (t += 1000),
    sizeOf: (dir) => (dir.includes("sat-3l-sm") ? bytes : 0),
    onProgress: (p) => seen.push(p),
    download: async () => {
      for (bytes = 0; bytes < MODELS_BYTES; bytes += MODELS_BYTES / 4) await new Promise((r) => setTimeout(r, 5));
      return "ok";
    },
  });
  assert.equal(result, "ok");
  const bar = seen.map((p) => p.fraction);
  assert.ok(bar[0] >= 0.4 && bar[0] < 0.42);
  assert.deepEqual(bar, [...bar].sort((a, b) => a - b));
  assert.ok(bar.some((f) => f > 0.6 && f < 0.8), "moves on the way");
  assert.equal(bar.at(-1), 1);
  assert.ok(seen.every((p) => p.resumed && p.text === "Downloading text-processing models…"));
  assert.ok(seen.some((p) => /MB of 452 MB/.test(p.detail)));
});

test("setup models: a failed download is passed on, and the watching stops", async () => {
  let looks = 0;
  await assert.rejects(
    trackModels({ modelsDir: "/m", pollMs: 1, sizeOf: () => (looks++, 0), onProgress: () => {}, download: async () => { throw new Error("offline"); } }),
    /offline/,
  );
  const after = looks;
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(looks, after);
});
