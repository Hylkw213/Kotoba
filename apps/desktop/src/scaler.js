// Engine pool reconciler (GPU flavor only). The api decides how many Kokoro
// engines should run (`GET /api/engines/pool` -> `desired`, from free video
// memory and the queue; apps/api/app/services/engine_scaler.py); this
// module owns the processes. One step per tick:
//
//   - the api's socket list differs from ours (api restarted, an engine
//     died) -> PUT ours;
//   - more engines than desired -> PUT the shrunk list FIRST (the api
//     releases that engine's book and cancels its chunk), THEN stop the
//     process;
//   - fewer than desired -> start engine-K (lowest free K in 2..24), wait
//     until it answers /health, THEN PUT the grown list.
//
// Engine 1 (engine.sock) is the launch engine, never stopped here. All
// processes, extras included, are stopped by procs.down() when the app
// closes. Nothing is injected from Electron: tests drive `tick()`.
"use strict";

const { GPU_FLAVORS } = require("./gpu");


const MAX_ENGINES = 24;
const MIN_FREE_RAM_BYTES = 1.5 * 1024 ** 3;
const SPAWN_BACKOFF_MS = 30_000;
const HEALTHY_TIMEOUT_MS = 120_000;

function createEngineScaler({
  procs,
  specFor, // (name, sock) -> process spec (src/procs.js engineSpec)
  socketFor, // (k) -> socket path of engine k (k = 1 is the launch engine)
  apiRequest, // ({ method, path, json }) -> { status, body }
  flavor,
  freemem,
  now = Date.now,
  maxEngines = MAX_ENGINES,
  minFreeRam = MIN_FREE_RAM_BYTES,
  healthyTimeoutMs = HEALTHY_TIMEOUT_MS,
  intervalMs = 3000,
  log = () => {},
}) {
  const extras = []; // { k, name, sock } in start order; the launch engine is implicit
  let stopped = false;
  let busy = false;
  let timer = null;
  let noSpawnUntil = 0;

  const mySockets = () => [socketFor(1), ...extras.map((e) => e.sock)];
  const same = (a, b) => Array.isArray(b) && a.length === b.length && a.every((x, i) => x === b[i]);

  async function put() {
    const r = await apiRequest({ method: "PUT", path: "/api/engines/kokoro/pool", json: { sockets: mySockets() } });
    if (r.status !== 200) throw new Error(`PUT pool -> ${r.status}`);
  }

  function lowestFreeK() {
    const used = new Set(extras.map((e) => e.k));
    for (let k = 2; k <= maxEngines; k++) if (!used.has(k)) return k;
    return null;
  }

  async function tick() {
    if (stopped || !GPU_FLAVORS.includes(flavor)) return;
    // Engines that died on their own are forgotten; the resync below tells the api.
    for (let i = extras.length - 1; i >= 0; i--) if (!procs.isRunning(extras[i].name)) extras.splice(i, 1);

    const r = await apiRequest({ method: "GET", path: "/api/engines/pool" });
    if (r.status !== 200 || !r.body || typeof r.body !== "object") return;
    const desired = Math.max(1, Math.min(Number(r.body.desired) || 1, maxEngines));

    if (!same(mySockets(), r.body.sockets)) {
      await put();
      return;
    }
    const running = 1 + extras.length;
    if (running > desired) {
      const victim = extras[extras.length - 1];
      extras.pop();
      log(`pool: stopping ${victim.name} (desired ${desired})`);
      try {
        await put(); // the api lets go of it before the process goes away
      } catch (err) {
        extras.push(victim);
        throw err;
      }
      await procs.stopExtra(victim.name);
      return;
    }
    if (running < desired) {
      if (now() < noSpawnUntil) return;
      if (freemem() < minFreeRam) return; // RAM sanity: a Kokoro process needs ~1.5 GB
      const k = lowestFreeK();
      if (k === null) return;
      const name = `engine-${k}`;
      const sock = socketFor(k);
      log(`pool: starting ${name} (desired ${desired})`);
      procs.startExtra(specFor(name, sock));
      const ok = await procs.waitEngineHealthy(name, sock, healthyTimeoutMs);
      if (!ok || stopped) {
        noSpawnUntil = now() + SPAWN_BACKOFF_MS;
        await procs.stopExtra(name);
        return;
      }
      extras.push({ k, name, sock });
      await put();
    }
  }

  async function guardedTick() {
    if (busy) return;
    busy = true;
    try {
      await tick();
    } catch (err) {
      log(`pool: ${err && err.message ? err.message : err}`);
    } finally {
      busy = false;
    }
  }

  return {
    tick,
    start() {
      if (!GPU_FLAVORS.includes(flavor) || timer) return;
      timer = setInterval(guardedTick, intervalMs);
      timer.unref?.();
    },
    // Stop reconciling; the processes themselves are stopped by procs.down().
    stop() {
      stopped = true;
      if (timer) clearInterval(timer);
      timer = null;
    },
    extras: () => extras.map((e) => e.name),
  };
}

module.exports = { createEngineScaler, MAX_ENGINES, MIN_FREE_RAM_BYTES };
