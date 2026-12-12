"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { createVoiceModels, offeredModels } = require("../src/voicemodels");
const { processSpecs, engineSpec } = require("../src/procs");

function setup({ wanted = [], offered = ["kitten", "zonos", "voxcpm"], healthy = true } = {}) {
  const events = [];
  const alive = new Set();
  const state = { wanted, healthy, t: 1_000_000 };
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
    apiRequest: async () => ({ status: 200, body: { engines: ["kokoro", ...state.wanted] } }),
    offered,
    now: () => state.t,
  });
  return { vm, events, alive, state };
}

test("voicemodels: VoxCPM2 is offered only with a GPU runtime, nothing on Windows", () => {
  assert.deepEqual(offeredModels({ flavor: "rocm", platform: "linux" }), ["kitten", "zonos", "voxcpm"]);
  assert.deepEqual(offeredModels({ flavor: "cuda", platform: "linux" }), ["kitten", "zonos", "voxcpm"]);
  assert.deepEqual(offeredModels({ flavor: "cpu", platform: "linux" }), ["kitten", "zonos"]);
  assert.deepEqual(offeredModels({ flavor: "cpu", platform: "win32" }), []);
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
