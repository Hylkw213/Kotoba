"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { createVoiceModels, offeredModels } = require("../src/voicemodels");
const { processSpecs, engineSpec } = require("../src/procs");

function setup({ wanted = [], offered = ["kitten", "zonos", "voxcpm"], healthy = true, packages = null } = {}) {
  const events = [];
  const alive = new Set();
  const state = { wanted, healthy, t: 1_000_000, reports: [] };
  const procs = {
    isRunning: (n) => alive.has(n),
    startExtra: (spec) => {
      alive.add(spec.name);
      events.push(`start ${spec.name} ${spec.env.ENGINE_UDS}`);
    },
    waitEngineHealthy: async (n) => state.healthy,
    stopExtra: async (n) => {
      alive.delete(n);
      events.push(`stop ${n}`);
    },
  };
  const vm = createVoiceModels({
    procs,
    specFor: (id, name, sock) => ({ name, env: { ENGINE_UDS: sock, ENGINE_ID: id } }),
    socketFor: (id) => `/r/engine-${id}.sock`,
    apiRequest: async ({ method, path, json }) => {
      if (method === "PUT" && path === "/api/engines/packages") {
        state.reports.push(json);
        return { status: 204, body: "" };
      }
      return { status: 200, body: { engines: ["kokoro", ...state.wanted] } };
    },
    packages,
    offered,
    log: () => {},
    now: () => state.t,
  });
  return { vm, events, alive, state };
}

test("voicemodels: every model on Linux (the api applies the device rule), nothing on Windows", () => {
  // Every model on Linux, whatever the GPU: the api decides what the device
  // can run (engines.yaml gpu_only) and never asks for a process it can't.
  assert.deepEqual(offeredModels({ platform: "linux" }), ["kitten", "zonos", "voxcpm"]);
  assert.deepEqual(offeredModels({ platform: "win32" }), []);
});

test("voicemodels: starts the engines of models turned on, stops the ones turned off", async () => {
  const { vm, events, state } = setup({ wanted: ["kitten"] });
  await vm.tick();
  assert.deepEqual(events, ["start engine-kitten /r/engine-kitten.sock"]);
  await vm.tick();
  assert.equal(events.length, 1, "already running: nothing to do");
  state.wanted = ["zonos"];
  await vm.tick();
  assert.deepEqual(events.slice(1), ["stop engine-kitten", "start engine-zonos /r/engine-zonos.sock"]);
  assert.deepEqual(vm.running(), ["zonos"]);
});

test("voicemodels: a model not offered here is never started (VoxCPM2 on the CPU)", async () => {
  const { vm, events } = setup({ wanted: ["voxcpm"], offered: ["kitten", "zonos"] });
  await vm.tick();
  assert.deepEqual(events, []);
});

test("voicemodels: an engine that exits is started again after the back-off", async () => {
  const { vm, events, alive, state } = setup({ wanted: ["kitten"] });
  await vm.tick();
  alive.delete("engine-kitten"); // it died
  await vm.tick();
  assert.equal(events.length, 1, "not at once");
  state.t += 31_000;
  await vm.tick();
  assert.deepEqual(events.slice(1), ["start engine-kitten /r/engine-kitten.sock"]);
});

test("voicemodels: an engine that never answers is stopped and retried later", async () => {
  const { vm, events, state } = setup({ wanted: ["zonos"], healthy: false });
  await vm.tick();
  assert.deepEqual(events, ["start engine-zonos /r/engine-zonos.sock", "stop engine-zonos"]);
  await vm.tick();
  assert.equal(events.length, 2);
  state.healthy = true;
  state.t += 31_000;
  await vm.tick();
  assert.deepEqual(events.slice(2), ["start engine-zonos /r/engine-zonos.sock"]);
});

// Packages whose install the test finishes (or fails) by hand.
function fakePackages() {
  const p = {
    ready: false,
    installs: 0,
    downloadMb: 380,
    isReady: () => p.ready,
    install: ({ onProgress, signal }) => {
      p.installs += 1;
      return new Promise((resolve, reject) => {
        p.progress = (fraction) => onProgress({ fraction });
        p.finish = () => {
          p.ready = true;
          resolve();
        };
        p.fail = reject;
        signal.addEventListener("abort", () => reject(new Error("aborted")));
      });
    },
  };
  return p;
}
const settle = () => new Promise((r) => setImmediate(r));

test("voicemodels: the packages are installed when a model is turned on, and its engine starts after", async () => {
  const packages = fakePackages();
  const { vm, events, state } = setup({ packages });
  await vm.tick();
  assert.equal(packages.installs, 0, "nothing on: nothing installed");
  assert.deepEqual(state.reports, [{ download_mb: 380 }]);
  state.wanted = ["kitten"];
  await vm.tick();
  await settle();
  packages.progress(0.5);
  await vm.tick();
  assert.equal(packages.installs, 1);
  assert.deepEqual(events, []);
  assert.deepEqual(state.reports.slice(1), [{ download_mb: 380, pct: 0 }, { download_mb: 380, pct: 50 }]);
  packages.finish();
  await settle();
  await vm.tick();
  assert.deepEqual(state.reports.at(-1), { download_mb: 0 });
  assert.deepEqual(events, ["start engine-kitten /r/engine-kitten.sock"]);
});

test("voicemodels: a failed package install is reported, and tried again after the back-off", async () => {
  const packages = fakePackages();
  const { vm, state } = setup({ wanted: ["zonos"], packages });
  await vm.tick();
  await settle();
  packages.fail(new Error("no network"));
  await settle();
  assert.match(state.reports.at(-1).error, /internet connection/);
  await vm.tick();
  assert.equal(packages.installs, 1);
  assert.match(state.reports.at(-1).error, /internet connection/, "the message stays until the next try");
  state.t += 31_000;
  await vm.tick();
  assert.equal(packages.installs, 2);
});

test("voicemodels: turning the model off stops the package install", async () => {
  const packages = fakePackages();
  const { vm, state } = setup({ wanted: ["kitten"], packages });
  await vm.tick();
  await settle();
  state.wanted = [];
  await vm.tick();
  await settle();
  assert.equal(state.reports.at(-1).error, null);
  await vm.tick();
  assert.equal(packages.installs, 1);
});

test("procs: only the voice models get their packages on PYTHONPATH", () => {
  const o = { python: "/py", sock: "/s", pythonPath: "/src", flavor: "cpu", dataDir: "/d", modelsDir: "/m", homeDir: "/h", modelPackages: "/pk" };
  assert.equal(engineSpec({ ...o, engineId: "kitten" }).env.PYTHONPATH, ["/src", "/pk"].join(require("node:path").delimiter));
  assert.equal(engineSpec({ ...o, engineId: "kokoro" }).env.PYTHONPATH, "/src");
});

test("procs: a voice model engine spec runs its own module; the api gets every model's socket", () => {
  const spec = engineSpec({ python: "/py", sock: "/r/engine-zonos.sock", name: "engine-zonos", engineId: "zonos", pythonPath: "/s", flavor: "rocm", dataDir: "/d", modelsDir: "/m", homeDir: "/h" });
  assert.equal(spec.env.ENGINE_MODULE, "engine_zonos.engine");
  assert.equal(spec.env.ENGINE_UDS, "/r/engine-zonos.sock");
  assert.equal(spec.env.ENGINE_DEVICE, "cuda");
  const [, api] = processSpecs({
    python: "/py", apiSock: "/a", engineSock: "/e", pythonPath: "/s", flavor: "cpu", dataDir: "/d", modelsDir: "/m", staticDir: "/st", homeDir: "/h",
    modelSocks: { kitten: "/r/engine-kitten.sock", zonos: "/r/engine-zonos.sock" },
  });
  assert.equal(api.env.KOTOBA_ENGINES, "kokoro,kitten,zonos");
  assert.equal(api.env.KOTOBA_DEVICE, "cpu");
  assert.equal(api.env.ENGINE_UDS_KITTEN, "/r/engine-kitten.sock");
  assert.equal(api.env.ENGINE_URL_ZONOS, "http://kotoba");
  assert.equal(api.env.ENGINE_UDS_VOXCPM, undefined);
});
