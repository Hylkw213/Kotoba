"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const { createEngines } = require("../src/engines");
const { engineName, engineModule, offeredModels } = require("../src/enginelist");
const { processSpecs, engineSpec } = require("../src/procs");

const settle = () => new Promise((r) => setImmediate(r));
const sock = (id, k = 1) => `/r/${engineName(id, k)}.sock`;

// A fake procs + api: records the ORDER of every effect. `counts` and
// `wanted` are what the api asks for; `api.pools` what it was last told.
// Kokoro's first process runs already, unless `launched` is empty.
function setup({ counts = {}, wanted = [], offered = ["kitten", "zonos", "voxcpm"], pools = true, healthy = true, freemem = 8 * 1024 ** 3, packages = null, launched = ["kokoro"] } = {}) {
  const events = [];
  const loads = [];
  const alive = new Set();
  const api = { counts, wanted, pools: { kokoro: [sock("kokoro")] }, status: 200, putStatus: 200 };
  const state = { healthy, freemem, t: 1_000_000, reports: [] };
  const procs = {
    isRunning: (n) => alive.has(n),
    startExtra: (spec) => {
      alive.add(spec.name);
      events.push(`start ${spec.name}`);
    },
    waitEngineHealthy: async (...args) => (typeof state.healthy === "function" ? state.healthy(...args) : state.healthy),
    stopExtra: async (n) => {
      alive.delete(n);
      events.push(`stop ${n}`);
    },
  };
  const engines = createEngines({
    procs,
    specFor: (engineId, name, s) => ({ name, env: { ENGINE_UDS: s, ENGINE_ID: engineId } }),
    socketFor: sock,
    apiRequest: async ({ method, path: p, json }) => {
      if (p === "/api/engines/packages") {
        state.reports.push(json);
        return { status: 204, body: "" };
      }
      if (method === "POST") {
        loads.push(p);
        return { status: 202, body: {} };
      }
      if (method === "GET") {
        const ids = ["kokoro", ...api.wanted];
        const sockets = Object.fromEntries(ids.map((id) => [id, api.pools[id] || [sock(id)]]));
        return { status: api.status, body: { engines: ids, counts: { ...api.counts }, sockets } };
      }
      const id = p.split("/")[3];
      events.push(`put ${id} ${json.sockets.length}`);
      if (api.putStatus === 200) api.pools[id] = json.sockets;
      return { status: api.putStatus, body: {} };
    },
    offered,
    launched,
    pools,
    packages,
    freemem: () => state.freemem,
    now: () => state.t,
  });
  // One round, and whatever it started has answered.
  const tick = async () => {
    await engines.tick();
    await settle();
  };
  return { engines, tick, events, loads, alive, api, state };
}

test("engine names and modules: Kokoro's have no id, the others do", () => {
  assert.deepEqual([engineName("kokoro"), engineName("kokoro", 2), engineName("kitten"), engineName("kitten", 3)], ["engine", "engine-2", "engine-kitten", "engine-kitten-3"]);
  assert.equal(engineModule("zonos"), "engine_zonos.engine");
  assert.throws(() => engineModule("nope"), /unknown engine/);
});

test("engines: every voice model on Linux (the api applies the device rule), none on Windows", () => {
  assert.deepEqual(offeredModels({ platform: "linux" }), ["kitten", "zonos", "voxcpm"]);
  assert.deepEqual(offeredModels({ platform: "win32" }), []);
});

// ---- Kokoro, which comes with the app

const WARM = "/api/engines/kokoro/load?cpu_only=true";

test("engines: Kokoro starts at once, without waiting for the interval, and is loaded once it answers", async () => {
  const { engines, events, loads } = setup({ launched: [], pools: false, offered: [] });
  engines.start();
  await settle();
  await settle();
  assert.deepEqual(events, ["start engine"]);
  assert.deepEqual(loads, [WARM]);
  engines.stop();
});

test("engines: Kokoro comes back when it dies, isn't loaded again by itself, and never stops", async () => {
  const { tick, events, loads, alive, state } = setup({ launched: [] });
  await tick();
  await tick();
  assert.deepEqual(events, ["start engine"]);
  alive.delete("engine");
  await tick();
  assert.equal(events.length, 2, "at once: someone may be listening");
  state.t += 5_000;
  alive.delete("engine");
  await tick();
  assert.equal(events.length, 2, "again so soon: not at once");
  state.t += 31_000;
  await tick();
  assert.equal(events.length, 3);
  state.t += 61_000;
  alive.delete("engine");
  await tick();
  assert.deepEqual(events, Array(4).fill("start engine"));
  assert.equal(loads.length, 1);
});

test("engines: Kokoro gets no extras before it answers, and doesn't wait for the voice models' packages", async () => {
  const { tick, events, state } = setup({ launched: [], counts: { kokoro: 2 }, wanted: ["kitten"], packages: { isReady: () => false, install: () => new Promise(() => {}) } });
  let answer;
  state.healthy = () => new Promise((r) => (answer = r));
  await tick();
  assert.deepEqual(events, ["start engine"]);
  await tick();
  assert.deepEqual(events, ["start engine"]);
  state.healthy = true;
  answer(true);
  await settle();
  await settle();
  assert.deepEqual(events.slice(0, 2), ["start engine", "start engine-2"]);
});

test("engines: on Windows Kokoro runs already: only loaded", async () => {
  const { engines, events, loads } = setup({ pools: false, offered: [] });
  engines.start();
  await settle();
  assert.deepEqual(events, []);
  assert.deepEqual(loads, [WARM]);
});

test("engines: on Windows Kokoro is loaded only once it answers, and once", async () => {
  const { engines, events, loads, state } = setup({ pools: false, offered: [] });
  const asked = [];
  let answer;
  state.healthy = (...args) => (asked.push(args), new Promise((r) => (answer = r)));
  engines.start();
  await settle();
  assert.deepEqual(asked, [["engine", sock("kokoro"), 180_000]]);
  assert.deepEqual(loads, [], "it can still be importing: the api would give up");
  answer(true);
  await settle();
  assert.deepEqual(loads, [WARM]);
  engines.start();
  answer(true);
  await settle();
  assert.deepEqual([loads, events], [[WARM], []]);
});

for (const [how, end] of [
  ["never answers", ({ answer }) => answer(false)],
  ["answers after stop()", ({ engines, answer }) => (engines.stop(), answer(true))],
]) {
  test(`engines: on Windows a Kokoro that ${how} isn't loaded`, async () => {
    const { engines, events, loads, state } = setup({ pools: false, offered: [] });
    let answer;
    state.healthy = () => new Promise((r) => (answer = r));
    engines.start();
    await settle();
    end({ engines, answer });
    await settle();
    assert.deepEqual([loads, events], [[], []], "nor stopped: it isn't this module's");
  });
}

// ---- voice models

test("engines: starts the voice models the api wants now, stops the others", async () => {
  const { engines, tick, events, api } = setup({ wanted: ["kitten"] });
  await tick();
  assert.deepEqual(events, ["start engine-kitten"]);
  await tick();
  assert.equal(events.length, 1, "already running: nothing to do");
  api.wanted = ["zonos"];
  await tick();
  assert.deepEqual(events.slice(1), ["stop engine-kitten", "start engine-zonos"]);
  assert.deepEqual(engines.running(), ["engine-zonos"]);
});

test("engines: a model that isn't offered here is never started", async () => {
  const { tick, events } = setup({ wanted: ["voxcpm"], offered: ["kitten", "zonos"] });
  await tick();
  assert.deepEqual(events, []);
});

test("engines: a voice model that exits is started again after the back-off", async () => {
  const { tick, events, alive, state } = setup({ wanted: ["kitten"] });
  await tick();
  alive.delete("engine-kitten");
  await tick();
  assert.equal(events.length, 1, "not at once");
  state.t += 31_000;
  await tick();
  assert.deepEqual(events.slice(1), ["start engine-kitten"]);
});

test("engines: a voice model that never answers is stopped and retried later", async () => {
  const { tick, events, state } = setup({ wanted: ["zonos"], healthy: false });
  await tick();
  assert.deepEqual(events, ["start engine-zonos", "stop engine-zonos"]);
  await tick();
  assert.equal(events.length, 2);
  state.healthy = true;
  state.t += 31_000;
  await tick();
  assert.deepEqual(events.slice(2), ["start engine-zonos"]);
});

test("engines: a voice model no longer needed while it starts is stopped at once", async () => {
  const { tick, events, state, api } = setup({ wanted: ["zonos"] });
  let answer;
  state.healthy = () => new Promise((r) => (answer = r));
  await tick();
  api.wanted = [];
  await tick();
  assert.deepEqual(events, ["start engine-zonos", "stop engine-zonos"]);
  answer(false); // the wait ends because the process is gone
  await settle();
  api.wanted = ["zonos"];
  await tick();
  assert.deepEqual(events.slice(2), ["start engine-zonos"], "no back-off: it didn't fail");
});

// ---- several processes of one engine

test("engines: adds one at a time -- it answers, THEN the api is told", async () => {
  const { tick, events, api } = setup({ counts: { kokoro: 3 } });
  await tick();
  assert.deepEqual(events.slice(0, 2), ["start engine-2", "put kokoro 2"]);
  await tick();
  await tick();
  await tick();
  assert.deepEqual(events, ["start engine-2", "put kokoro 2", "start engine-3", "put kokoro 3"]);
  assert.deepEqual(api.pools.kokoro, [sock("kokoro"), sock("kokoro", 2), sock("kokoro", 3)]);
});

async function grown(opts) {
  const s = setup(opts);
  for (let i = 0; i < 6; i++) await s.tick();
  s.events.length = 0;
  return s;
}

test("engines: removes one at a time -- the api is told FIRST, then the process stops", async () => {
  const { engines, tick, events, api } = await grown({ counts: { kokoro: 3 } });
  api.counts = { kokoro: 1 };
  await tick();
  assert.deepEqual(events, ["put kokoro 2", "stop engine-3"]);
  await tick();
  assert.deepEqual(events.slice(2), ["put kokoro 1", "stop engine-2"]);
  assert.deepEqual(engines.running(), []);
});

test("engines: an api that doesn't take the shorter list keeps the process", async () => {
  const { engines, tick, events, api } = await grown({ counts: { kokoro: 2 } });
  api.counts = { kokoro: 1 };
  api.putStatus = 409;
  await tick();
  assert.deepEqual(events, ["put kokoro 1"]);
  assert.deepEqual(engines.running(), ["engine-2"]);
  api.putStatus = 200;
  await tick();
  assert.deepEqual(events.slice(1), ["put kokoro 1", "stop engine-2"]);
});

test("engines: never more than 24, and the lowest free number is used again", async () => {
  const { engines, tick, events, alive, api } = setup({ counts: { kokoro: 99 } });
  for (let i = 0; i < 60; i++) await tick();
  assert.equal(engines.running().length, 23);
  assert.ok(api.pools.kokoro.includes(sock("kokoro", 24)));
  events.length = 0;
  alive.delete("engine-7");
  for (let i = 0; i < 3; i++) await tick();
  assert.deepEqual(events, ["put kokoro 23", "start engine-7", "put kokoro 24"]);
});

test("engines: little free RAM blocks adding one", async () => {
  const { tick, events } = setup({ counts: { kokoro: 2 }, freemem: 1024 ** 3 });
  await tick();
  assert.deepEqual(events, []);
});

test("engines: without a graphics card there is one of each, whatever the api says", async () => {
  const { tick, events } = setup({ pools: false, counts: { kokoro: 5, kitten: 5 }, wanted: ["kitten"] });
  await tick();
  await tick();
  assert.deepEqual(events, ["start engine-kitten"]);
});

test("engines: with only Kokoro and one of it (Windows) the api isn't even asked", async () => {
  const { tick, events } = setup({ pools: false, offered: [], counts: { kokoro: 5 } });
  await tick();
  assert.deepEqual(events, []);
});

test("engines: an extra that never answers is stopped and retried after a back-off", async () => {
  const { tick, events, state } = setup({ counts: { kokoro: 2 }, healthy: false });
  await tick();
  assert.deepEqual(events, ["start engine-2", "stop engine-2"]);
  await tick();
  assert.equal(events.length, 2, "backing off");
  state.t += 31_000;
  state.healthy = true;
  await tick();
  assert.deepEqual(events.slice(2), ["start engine-2", "put kokoro 2"]);
});

test("engines: the api hears our list when it has another (it restarted, an engine died)", async () => {
  const { tick, events, alive, api } = await grown({ counts: { kokoro: 2 } });
  api.pools.kokoro = [sock("kokoro")]; // it restarted: knows of one engine, so it asks for one
  api.counts = { kokoro: 1 };
  await tick();
  assert.deepEqual(events, ["put kokoro 2"], "told, nothing stopped");
  api.counts = { kokoro: 2 };
  events.length = 0;
  alive.delete("engine-2");
  await tick();
  await tick();
  assert.deepEqual(events, ["put kokoro 1", "start engine-2", "put kokoro 2"]);
});

test("engines: extras that keep stopping are started again after a back-off", async () => {
  const { tick, events, alive, state } = await grown({ counts: { kokoro: 2 } });
  alive.delete("engine-2");
  await tick();
  await tick();
  assert.deepEqual(events, ["put kokoro 1", "start engine-2", "put kokoro 2"], "once: at once");
  events.length = 0;
  alive.delete("engine-2");
  await tick();
  await tick();
  assert.deepEqual(events, ["put kokoro 1"], "again: not yet");
  state.t += 31_000;
  await tick();
  assert.deepEqual(events, ["put kokoro 1", "start engine-2", "put kokoro 2"]);
});

test("engines: when the queue moves to another engine, the first one's extras go before it grows", async () => {
  const { engines, tick, events, api } = await grown({ counts: { kokoro: 3 }, wanted: ["kitten"] });
  api.counts = { kitten: 3 };
  for (let i = 0; i < 8; i++) await tick();
  assert.deepEqual(events, [
    "put kokoro 2", "stop engine-3", "put kokoro 1", "stop engine-2",
    "start engine-kitten-2", "put kitten 2", "start engine-kitten-3", "put kitten 3",
  ]);
  assert.deepEqual(engines.running(), ["engine-kitten", "engine-kitten-2", "engine-kitten-3"]);
});

test("engines: a voice model gets no extras before its own first process answers", async () => {
  const { tick, events, state } = setup({ counts: { kitten: 3 }, wanted: ["kitten"] });
  let answer;
  state.healthy = () => new Promise((r) => (answer = r));
  await tick();
  await tick();
  assert.deepEqual(events, ["start engine-kitten"]);
  answer(true);
  await settle();
  await tick();
  assert.deepEqual(events, ["start engine-kitten", "start engine-kitten-2"]);
});

test("engines: a voice model that isn't needed any more loses its extras first, then stops", async () => {
  const { tick, events, api } = await grown({ counts: { kitten: 2 }, wanted: ["kitten"] });
  api.wanted = [];
  api.counts = {};
  for (let i = 0; i < 4; i++) await tick();
  assert.deepEqual(events, ["put kitten 1", "stop engine-kitten-2", "stop engine-kitten"]);
});

test("engines: a voice model's first process that dies comes back while its extras keep working", async () => {
  const { engines, tick, events, alive, state } = await grown({ counts: { kitten: 2 }, wanted: ["kitten"] });
  alive.delete("engine-kitten");
  await tick();
  assert.deepEqual(events, []);
  state.t += 31_000;
  await tick();
  assert.deepEqual(events, ["start engine-kitten"]);
  assert.deepEqual(engines.running().sort(), ["engine-kitten", "engine-kitten-2"]);
});

test("engines: one that is slow to start holds up nothing else", async () => {
  const { tick, events, api, state } = await grown({ counts: { kokoro: 3 } });
  let answer;
  state.healthy = () => new Promise((r) => (answer = r));
  api.wanted = ["zonos"];
  await tick();
  assert.deepEqual(events, ["start engine-zonos"]);
  api.counts = { kokoro: 1 }; // video memory is needed now
  await tick();
  await tick();
  assert.deepEqual(events.slice(1), ["put kokoro 2", "stop engine-3", "put kokoro 1", "stop engine-2"]);
  answer(true);
});

test("engines: stop() ends it, also for an engine that was still starting", async () => {
  const { engines, tick, events, state } = setup({ counts: { kokoro: 2 } });
  let answer;
  state.healthy = () => new Promise((r) => (answer = r));
  await tick();
  engines.stop();
  answer(true);
  await tick();
  assert.deepEqual(events, ["start engine-2"], "no report to the api; procs.down() stops the process");
});

test("engines: an api that doesn't answer changes nothing", async () => {
  const { tick, events, api } = await grown({ counts: { kokoro: 2 } });
  api.status = 503;
  await tick();
  assert.deepEqual(events, []);
});

// ---- the packages voice models need (CPU runtime)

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
const cpu = (opts) => setup({ pools: false, ...opts });

test("packages: installed when a model is first wanted, and its engine starts after", async () => {
  const packages = fakePackages();
  const { tick, events, state, api } = cpu({ packages });
  await tick();
  assert.equal(packages.installs, 0, "nothing wanted: nothing installed");
  assert.deepEqual(state.reports, [{ download_mb: 380 }]);
  api.wanted = ["kitten"];
  await tick();
  packages.progress(0.5);
  await tick();
  assert.equal(packages.installs, 1);
  assert.deepEqual(events, []);
  assert.deepEqual(state.reports.slice(1), [{ download_mb: 380, pct: 0 }, { download_mb: 380, pct: 50 }]);
  packages.finish();
  await settle();
  await tick();
  assert.deepEqual(state.reports.at(-1), { download_mb: 0 });
  assert.deepEqual(events, ["start engine-kitten"]);
});

test("packages: a failed install is reported, and tried again after the back-off", async () => {
  const packages = fakePackages();
  const { tick, state } = cpu({ wanted: ["zonos"], packages });
  await tick();
  packages.fail(new Error("no network"));
  await settle();
  assert.match(state.reports.at(-1).error, /internet connection/);
  await tick();
  assert.equal(packages.installs, 1);
  assert.match(state.reports.at(-1).error, /internet connection/, "the message stays until the next try");
  state.t += 31_000;
  await tick();
  assert.equal(packages.installs, 2);
});

test("packages: a model that isn't wanted any more stops the install", async () => {
  const packages = fakePackages();
  const { tick, state, api } = cpu({ wanted: ["kitten"], packages });
  await tick();
  api.wanted = [];
  await tick();
  assert.equal(state.reports.at(-1).error, null);
  await tick();
  assert.equal(packages.installs, 1);
});

test("procs: only the voice models get their packages on PYTHONPATH", () => {
  const o = { python: "/py", sock: "/s", pythonPath: "/src", flavor: "cpu", dataDir: "/d", modelsDir: "/m", homeDir: "/h", modelPackages: "/pk" };
  assert.equal(engineSpec({ ...o, engineId: "kitten" }).env.PYTHONPATH, ["/src", "/pk"].join(path.delimiter));
  assert.equal(engineSpec({ ...o, engineId: "kokoro" }).env.PYTHONPATH, "/src");
});

test("procs: a voice model engine spec runs its own module; the api gets every model's socket", () => {
  const spec = engineSpec({ python: "/py", sock: sock("zonos"), engineId: "zonos", pythonPath: "/s", flavor: "rocm", dataDir: "/d", modelsDir: "/m", homeDir: "/h" });
  assert.equal(spec.name, "engine-zonos");
  assert.equal(spec.env.ENGINE_MODULE, "engine_zonos.engine");
  assert.equal(spec.env.ENGINE_UDS, "/r/engine-zonos.sock");
  assert.equal(spec.env.ENGINE_DEVICE, "cuda");
  const [api] = processSpecs({
    python: "/py", apiSock: "/a", engineSock: "/e", pythonPath: "/s", flavor: "cpu", dataDir: "/d", modelsDir: "/m", staticDir: "/st", homeDir: "/h",
    modelSocks: { kitten: sock("kitten"), zonos: sock("zonos") },
  });
  assert.equal(api.env.KOTOBA_ENGINES, "kokoro,kitten,zonos");
  assert.equal(api.env.KOTOBA_DEVICE, "cpu");
  assert.equal(api.env.ENGINE_UDS_KITTEN, "/r/engine-kitten.sock");
  assert.equal(api.env.ENGINE_URL_ZONOS, "http://kotoba");
  assert.equal(api.env.ENGINE_UDS_VOXCPM, undefined);
});
