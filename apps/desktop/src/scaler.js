// Engine pool reconciler (GPU flavor only). The api decides which engine to
// grow and how many of it should run (`GET /api/engines/pool` -> `engine_id`
// and `desired`, from free video memory, the CPU and the queue: the engine
// of the book being prepared; apps/api/app/services/engine_scaler.py); this
// module owns the processes. One step per tick:
//
//   - extras of another engine than the api's (the queue moved on to a book
//     on another model) -> PUT that engine's shrunk list, then stop one;
//   - the api's socket list differs from ours (api restarted, an engine
//     died) -> PUT ours;
//   - more engines than desired -> PUT the shrunk list FIRST (the api
//     releases that engine's book and cancels its chunk), THEN stop the
//     process;
//   - fewer than desired -> start engine-K (lowest free K in 2..24), wait
//     until it answers /health, THEN PUT the grown list.
//
// Engine 1 of each engine id is its launch engine, never started or stopped
// here: Kokoro's (engine.sock) by the launcher, a voice model's by
// voicemodels.js; extras are only added while it runs. All processes,
// extras included, are stopped by procs.down() when the app closes.
// Nothing is injected from Electron: tests drive `tick()`.
"use strict";

const { GPU_FLAVORS } = require("./gpu");


const MAX_ENGINES = 24;
const MIN_FREE_RAM_BYTES = 1.5 * 1024 ** 3;
const SPAWN_BACKOFF_MS = 30_000;
const HEALTHY_TIMEOUT_MS = 120_000;

function createEngineScaler({
  procs,
  specFor, // (engineId, name, sock) -> process spec (src/procs.js engineSpec)
  socketFor, // (engineId, k) -> socket path of that engine's k-th process (k = 1: its launch engine)
  apiRequest, // ({ method, path, json }) -> { status, body }
  flavor,
  freemem,
  now = Date.now,
  maxEngines = MAX_ENGINES,
  minFreeRam = MIN_FREE_RAM_BYTES,
  healthyTimeoutMs = HEALTHY_TIMEOUT_MS,
  intervalMs = 3000,
  log = /** @type {(message: string) => void} */ (() => {}),
}) {
  const extras = []; // { engineId, k, name, sock } in start order; launch engines are implicit
  let stopped = false;
  let busy = false;
  let timer = null;
  let noSpawnUntil = 0;

  const extrasOf = (engineId) => extras.filter((e) => e.engineId === engineId);
  const mySockets = (engineId) => [socketFor(engineId, 1), ...extrasOf(engineId).map((e) => e.sock)];
  const same = (a, b) => Array.isArray(b) && a.length === b.length && a.every((x, i) => x === b[i]);
  // Kokoro's extras keep their old names (engine-2.log ...).
  const nameFor = (engineId, k) => (engineId === "kokoro" ? `engine-${k}` : `engine-${engineId}-${k}`);
  const launchName = (engineId) => (engineId === "kokoro" ? "engine" : `engine-${engineId}`);

  async function put(engineId) {
    const r = await apiRequest({
      method: "PUT",
      path: `/api/engines/${encodeURIComponent(engineId)}/pool`,
      json: { sockets: mySockets(engineId) },
    });
    if (r.status !== 200) throw new Error(`PUT pool -> ${r.status}`);
  }

  function lowestFreeK(engineId) {
    const used = new Set(extrasOf(engineId).map((e) => e.k));
    for (let k = 2; k <= maxEngines; k++) if (!used.has(k)) return k;
    return null;
  }

  /** Stops `victim` (an extra): the api lets go of it first. */
  async function retire(victim, why) {
    extras.splice(extras.indexOf(victim), 1);
    log(`pool: stopping ${victim.name} (${why})`);
    try {
      await put(victim.engineId);
    } catch (err) {
      extras.push(victim);
      throw err;
    }
    await procs.stopExtra(victim.name);
  }

  async function tick() {
    if (stopped || !GPU_FLAVORS.includes(flavor)) return;
    // Engines that died on their own are forgotten; the resync below tells the api.
    for (let i = extras.length - 1; i >= 0; i--) if (!procs.isRunning(extras[i].name)) extras.splice(i, 1);

    const r = await apiRequest({ method: "GET", path: "/api/engines/pool" });
    if (r.status !== 200 || !r.body || typeof r.body !== "object") return;
    const target = typeof r.body.engine_id === "string" ? r.body.engine_id : "kokoro";
    const desired = Math.max(1, Math.min(Number(r.body.desired) || 1, maxEngines));

    // The queue moved on to a book on another engine: its extras go first,
    // one per tick, so their video memory is free for the new engine's.
    const stale = extras.filter((e) => e.engineId !== target);
    if (stale.length > 0) {
      await retire(stale[stale.length - 1], `now growing ${target}`);
      return;
    }
    if (socketFor(target, 1) == null) return; // an engine this app doesn't run

    if (!same(mySockets(target), r.body.sockets)) {
      await put(target);
      return;
    }
    const mine = extrasOf(target);
    const running = 1 + mine.length;
    if (running > desired) {
      await retire(mine[mine.length - 1], `desired ${desired}`);
      return;
    }
    if (running < desired) {
      if (now() < noSpawnUntil) return;
      if (freemem() < minFreeRam) return; // RAM sanity: an engine process needs ~1.5 GB
      // A voice model's extras only while its own engine runs (it is off,
      // or voicemodels.js is restarting it).
      if (target !== "kokoro" && !procs.isRunning(launchName(target))) return;
      const k = lowestFreeK(target);
      if (k === null) return;
      const name = nameFor(target, k);
      const sock = socketFor(target, k);
      if (sock == null) return;
      log(`pool: starting ${name} (desired ${desired})`);
      procs.startExtra(specFor(target, name, sock));
      const ok = await procs.waitEngineHealthy(name, sock, healthyTimeoutMs);
      if (!ok || stopped) {
        noSpawnUntil = now() + SPAWN_BACKOFF_MS;
        await procs.stopExtra(name);
        return;
      }
      extras.push({ engineId: target, k, name, sock });
      await put(target);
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
