"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { createGpuSetup, firstStartOnCpu, keptDownload } = require("../src/gpusetup");

const NEW = { settings: {}, hadLibrary: false, hadRuntime: false, flavor: "rocm" };

test("gpu setup: a half-finished download is kept only while its card is there", () => {
  const start = { installing: "rocm", active: "cpu", detected: "rocm" };
  assert.equal(keptDownload(start), "rocm");
  assert.equal(keptDownload({ ...start, detected: "rocm-no-access" }), "rocm");
  assert.equal(keptDownload({ ...start, detected: "cpu" }), null);
  assert.equal(keptDownload({ ...start, active: "rocm" }), null);
  assert.equal(keptDownload({ ...start, installing: undefined }), null);
});

test("gpu setup: only a new user with a graphics card is started on the CPU", () => {
  assert.deepEqual(firstStartOnCpu(NEW), { computeDevice: "cpu", gpuOffer: true });
  assert.deepEqual(firstStartOnCpu({ ...NEW, flavor: "rocm-no-access" }), { computeDevice: "cpu", gpuOffer: true });
  assert.equal(firstStartOnCpu({ ...NEW, flavor: "cpu" }), null);
  // An update that needs new packages mustn't take the card away.
  assert.equal(firstStartOnCpu({ ...NEW, hadLibrary: true }), null);
  assert.equal(firstStartOnCpu({ ...NEW, hadRuntime: true }), null);
  assert.equal(firstStartOnCpu({ ...NEW, settings: { computeDevice: "auto" } }), null);
  assert.equal(firstStartOnCpu({ ...NEW, env: { KOTOBA_FLAVOR: "rocm" } }), null);
});

function setup({ flavor = "rocm", settings = {}, install = async () => {}, help = () => null } = {}) {
  const seen = [];
  const store = { ...settings };
  const gpu = createGpuSetup({
    detect: () => flavor,
    help,
    createRuntime: () => ({ isReady: () => false, install, setupBytes: 9.5e9 }),
    readSettings: () => store,
    writeSettings: (patch) => void Object.assign(store, patch),
    explain: (err) => `Explained: ${err.message}`,
    onChange: (s) => seen.push(s),
  });
  return { gpu, seen, store };
}

test("gpu setup: installs while Kotoba runs, and is used from the next start", async () => {
  const { gpu, seen, store } = setup({
    settings: { computeDevice: "cpu", gpuOffer: true },
    install: async ({ onProgress }) => onProgress({ fraction: 0.5, detail: "2 of 4 GB" }),
  });
  assert.deepEqual(gpu.state(), { name: "AMD", gb: 10, offer: true, phase: "idle" });
  const done = gpu.start();
  assert.equal(store.gpuDownload, "rocm");
  assert.equal(store.computeDevice, "cpu", "not before it is complete");
  await done;
  assert.deepEqual(seen.map((s) => [s.phase, s.fraction]), [["downloading", 0], ["downloading", 0.5], ["ready", undefined]]);
  assert.deepEqual([store.computeDevice, store.gpuDownload, store.gpuOffer], ["auto", undefined, undefined]);
});

test("gpu setup: closing Kotoba stops it, and the next start carries on", async () => {
  const install = ({ signal }) => new Promise((_, reject) => signal.addEventListener("abort", () => reject(new Error("aborted"))));
  const { gpu, seen, store } = setup({ install });
  const done = gpu.start();
  gpu.stop();
  await done;
  assert.deepEqual([store.gpuDownload, store.computeDevice], ["rocm", undefined]);
  assert.equal(seen.at(-1).phase, "downloading", "no error on the way out");

  const next = setup({ settings: store });
  next.gpu.resume();
  await new Promise((r) => setImmediate(r));
  assert.equal(next.store.computeDevice, "auto");
  const quiet = setup();
  quiet.gpu.resume();
  assert.deepEqual(quiet.seen, []);
});

test("gpu setup: nothing starts any more once Kotoba closes", async () => {
  let installs = 0;
  const { gpu } = setup({ settings: { gpuDownload: "rocm" }, install: async () => void installs++ });
  gpu.stop();
  gpu.resume();
  await gpu.start();
  assert.equal(installs, 0);
});

test("gpu setup: cancelled, it stays on the CPU, and can be started again", async () => {
  const ends = [];
  const { gpu, store } = setup({ settings: { computeDevice: "cpu" }, install: () => new Promise((resolve) => ends.push(resolve)) });
  const tick = () => new Promise((r) => setImmediate(r));
  const first = gpu.start();
  await tick();
  gpu.cancel();
  assert.deepEqual([gpu.state().phase, store.gpuDownload], ["idle", undefined]);
  const second = gpu.start();
  await tick();
  assert.equal(ends.length, 1, "not two at once");
  ends[0]();
  await first;
  await tick();
  assert.deepEqual([gpu.state().phase, store.computeDevice], ["downloading", "cpu"]);
  ends[1]();
  await second;
  assert.deepEqual([gpu.state().phase, store.computeDevice], ["ready", "auto"]);
});

test("gpu setup: a card picked in Settings stays picked; cancelled, the CPU is", async () => {
  const picked = setup({ settings: { computeDevice: "rocm", gpuDownload: "rocm" } });
  await picked.gpu.start();
  assert.equal(picked.store.computeDevice, "rocm");
  const never = setup({ settings: { computeDevice: "rocm" }, install: () => new Promise(() => {}) });
  void never.gpu.start();
  never.gpu.cancel();
  assert.deepEqual([never.store.computeDevice, never.store.gpuDownload], ["cpu", undefined], "or the next start begins again");
  // It hadn't started yet: the voice goes first.
  const waiting = setup({ settings: { computeDevice: "auto", gpuDownload: "rocm" } });
  waiting.gpu.cancel();
  assert.deepEqual([waiting.store.computeDevice, waiting.store.gpuDownload], ["cpu", undefined]);
});

test("gpu setup: says what went wrong or what is needed first, and can be tried again", async () => {
  let fail = true;
  const { gpu, store } = setup({ install: async () => { if (fail) throw new Error("no internet"); } });
  await gpu.start();
  assert.deepEqual([gpu.state().phase, gpu.state().error, store.gpuDownload], ["error", "Explained: no internet", "rocm"], "kept, for the next start");
  fail = false;
  await gpu.start();
  assert.equal(gpu.state().phase, "ready");

  const blocked = setup({ flavor: "rocm-no-access", help: () => ({ detail: "Join the group", command: "sudo x" }) });
  await blocked.gpu.start();
  assert.deepEqual([blocked.gpu.state().error, blocked.gpu.state().command], ["Join the group", "sudo x"]);
});

test("gpu setup: 'Not now' isn't asked again; no card means nothing to offer", () => {
  const { gpu } = setup({ settings: { gpuOffer: true } });
  gpu.later();
  assert.equal(gpu.state().offer, false);
  assert.equal(setup({ flavor: "cpu" }).gpu.state(), null);
});
