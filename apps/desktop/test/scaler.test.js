"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { createEngineScaler } = require("../src/scaler");

// A fake procs + api: records the ORDER of every effect.
function setup({ flavor = "rocm", desired = 1, freemem = 8 * 1024 ** 3, healthy = true, maxEngines } = {}) {
  const events = [];
  const alive = new Set();
  // The api's view: which engine it grows, and every engine's socket list.
  const api = { engine: "kokoro", desired, pools: { kokoro: ["/r/engine.sock"], kitten: ["/r/engine-kitten.sock"] }, status: 200 };
  Object.defineProperty(api, "sockets", {
    get: () => api.pools[api.engine],
    set: (v) => {
      api.pools[api.engine] = v;
    },
  });
  const state = { freemem, healthy, t: 1_000_000 };
  const procs = {
    isRunning: (n) => alive.has(n),
    startExtra: (spec) => {
      alive.add(spec.name);
      events.push(`start ${spec.name}`);
    },
    waitEngineHealthy: async (n) => {
      events.push(`wait ${n}`);
      return state.healthy;
    },
    stopExtra: async (n) => {
      alive.delete(n);
      events.push(`stop ${n}`);
    },
  };
  const scaler = createEngineScaler({
    procs,
    specFor: (engineId, name, sock) => ({ name, env: { ENGINE_UDS: sock, ENGINE_ID: engineId } }),
    socketFor: (engineId, k) =>
      engineId === "kokoro"
        ? k === 1 ? "/r/engine.sock" : `/r/engine-${k}.sock`
        : engineId === "kitten"
          ? k === 1 ? "/r/engine-kitten.sock" : `/r/engine-kitten-${k}.sock`
          : undefined,
    apiRequest: async ({ method, path, json }) => {
      if (method === "GET")
        return { status: 200, body: { engine_id: api.engine, desired: api.desired, sockets: api.pools[api.engine] } };
      const engineId = path.split("/")[3];
      events.push(engineId === "kokoro" ? `put ${json.sockets.length}` : `put ${engineId} ${json.sockets.length}`);
      api.pools[engineId] = json.sockets;
      return { status: 200, body: {} };
    },
    flavor,
    freemem: () => state.freemem,
    now: () => state.t,
    maxEngines,
  });
  return { scaler, events, api, state, alive, procs };
}

test("scaler: grows one engine per tick -- spawn, healthy, THEN the api is told", async () => {
  const { scaler, events, api } = setup({ desired: 3 });
  await scaler.tick();
  assert.deepEqual(events, ["start engine-2", "wait engine-2", "put 2"]);
  await scaler.tick();
  assert.deepEqual(events.slice(3), ["start engine-3", "wait engine-3", "put 3"]);
  await scaler.tick();
  assert.equal(events.length, 6, "at desired: nothing to do");
  assert.deepEqual(api.sockets, ["/r/engine.sock", "/r/engine-2.sock", "/r/engine-3.sock"]);
});

test("scaler: shrinks one per tick -- the api is told FIRST, then the process stops", async () => {
  const { scaler, events, api } = setup({ desired: 3 });
  await scaler.tick();
  await scaler.tick();
  events.length = 0;
  api.desired = 1;
  await scaler.tick();
  assert.deepEqual(events, ["put 2", "stop engine-3"]);
  await scaler.tick();
  assert.deepEqual(events.slice(2), ["put 1", "stop engine-2"]);
  assert.deepEqual(scaler.extras(), []);
});

test("scaler: reuses the lowest free index and never exceeds 24 engines", async () => {
  const { scaler, api, events } = setup({ desired: 24, maxEngines: 24 });
  for (let i = 0; i < 30; i++) await scaler.tick();
  assert.equal(scaler.extras().length, 23);
  assert.equal(api.sockets.length, 24);
  assert.ok(api.sockets.includes("/r/engine-24.sock"));
  api.desired = 99; // the api could never ask for more, but be safe
  const n = events.length;
  await scaler.tick();
  assert.equal(events.length, n);
  // free a middle slot: the next spawn takes it
  api.desired = 23;
  await scaler.tick(); // stops the last started (engine-24)
  api.desired = 24;
  await scaler.tick();
  assert.ok(scaler.extras().includes("engine-24"));
});

test("scaler: low free RAM blocks spawning", async () => {
  const { scaler, events } = setup({ desired: 2, freemem: 1 * 1024 ** 3 });
  await scaler.tick();
  assert.deepEqual(events, []);
});

test("scaler: the CPU flavor never scales, whatever the api says", async () => {
  const { scaler, events } = setup({ flavor: "cpu", desired: 5 });
  await scaler.tick();
  assert.deepEqual(events, []);
});

test("scaler: the cuda flavor scales like rocm", async () => {
  const { scaler, events } = setup({ flavor: "cuda", desired: 2 });
  await scaler.tick();
  assert.deepEqual(events, ["start engine-2", "wait engine-2", "put 2"]);
});

test("scaler: an engine that never gets healthy is stopped and retried only after a back-off", async () => {
  const { scaler, events, state } = setup({ desired: 2, healthy: false });
  await scaler.tick();
  assert.deepEqual(events, ["start engine-2", "wait engine-2", "stop engine-2"]);
  await scaler.tick();
  assert.equal(events.length, 3, "backing off");
  state.t += 31_000;
  state.healthy = true;
  await scaler.tick();
  assert.deepEqual(events.slice(3), ["start engine-2", "wait engine-2", "put 2"]);
});

test("scaler: resyncs the api when its list differs (api restarted, engine died)", async () => {
  const { scaler, events, api, alive } = setup({ desired: 2 });
  await scaler.tick();
  events.length = 0;
  api.sockets = ["/r/engine.sock"]; // api restarted: forgot the extra engine
  await scaler.tick();
  assert.deepEqual(events, ["put 2"]);
  events.length = 0;
  alive.delete("engine-2"); // the process died
  await scaler.tick();
  assert.deepEqual(events, ["put 1"], "tell the api first, regrow on the next tick");
  await scaler.tick();
  assert.deepEqual(events.slice(1), ["start engine-2", "wait engine-2", "put 2"]);
});

test("scaler: stop() ends reconciling", async () => {
  const { scaler, events } = setup({ desired: 3 });
  scaler.stop();
  await scaler.tick();
  assert.deepEqual(events, []);
});

test("scaler: grows the engine the api names, and moves over when the queue does", async () => {
  const { scaler, events, api, alive } = setup({ desired: 3 });
  alive.add("engine-kitten"); // the model's own engine runs (voicemodels.js)
  await scaler.tick();
  await scaler.tick();
  assert.deepEqual(api.pools.kokoro, ["/r/engine.sock", "/r/engine-2.sock", "/r/engine-3.sock"]);
  events.length = 0;

  // The next book is on Kitten: Kokoro's extras go first, one per tick, then Kitten grows.
  api.engine = "kitten";
  await scaler.tick();
  await scaler.tick();
  assert.deepEqual(events, ["put 2", "stop engine-3", "put 1", "stop engine-2"]);
  events.length = 0;
  await scaler.tick();
  await scaler.tick();
  assert.deepEqual(events, [
    "start engine-kitten-2", "wait engine-kitten-2", "put kitten 2",
    "start engine-kitten-3", "wait engine-kitten-3", "put kitten 3",
  ]);
  assert.deepEqual(scaler.extras(), ["engine-kitten-2", "engine-kitten-3"]);
});

test("scaler: never adds to a voice model whose own engine isn't running", async () => {
  const { scaler, events, api } = setup({ desired: 3 });
  api.engine = "kitten";
  await scaler.tick();
  assert.deepEqual(events, []);
  api.engine = "zonos"; // not run by this app at all
  await scaler.tick();
  assert.deepEqual(events, []);
});
