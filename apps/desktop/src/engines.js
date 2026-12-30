// Runs the engine processes the api asks for (ADR 0054). The api decides
// which engines should run and how many processes of each
// (`GET /api/engines/processes`: `engines`, `counts`); this module owns the
// processes and makes it so, one loop for every engine:
//
//   - Voice models (ADR 0038) start when they are wanted and stop when they
//     aren't.
//   - Kokoro, which comes with the app, starts at the first round, once the
//     window is open: reading doesn't wait for a voice (ADR 0056). It is
//     started again when it dies and never stopped here. Then the api is asked
//     to load it on the CPU, so the first Play is quick. On Windows its first
//     process starts with the api instead (procs.js processSpecs), which has
//     to know its port.
//   - Extra processes, on a GPU only (`pools`): several engines work on one
//     book (ADR 0036). One is added at a time, and only while the engine's
//     first process runs.
//
// What the api needs to know, in which order:
//
//   - a started extra answers /health FIRST, then the api gets the longer
//     list of sockets (`PUT /api/engines/<id>/pool`);
//   - an extra that goes is taken off the api's list FIRST (the api cancels
//     its part and gives its book back), then its process is stopped;
//   - the api's list differs from ours (it restarted, an engine died): it
//     gets ours before anything is stopped, or it would ask for the one
//     engine it knows of.
//
// Starting an engine takes seconds to minutes and never holds up the rest:
// meanwhile another one can still be stopped to free video memory.
//
// Every process, extras included, is stopped by procs.down() when the app
// closes. Nothing is injected from Electron (an always-on server can run
// this as it is): tests drive `tick()`.
"use strict";

const { ENGINES, MAX_PER_ENGINE, engineName, alwaysRuns } = require("./enginelist");
const { createEnginePackages } = require("./enginepackages");

const MIN_FREE_RAM_BYTES = 1.5 * 1024 ** 3;
const BACKOFF_MS = 30_000;
// Kokoro and extras are started again at once, unless one also stopped this short a time ago.
const STEADY_MS = 60_000;
const HEALTHY_TIMEOUT_MS = 180_000;

/**
 * @typedef {{ engineId: string, k: number, name: string, sock: string, running: boolean }} EngineProcess
 */

function createEngines({
  procs,
  specFor, // (engineId, name, sock) -> process spec (procs.js engineSpec)
  socketFor, // (engineId, k) -> socket path (Windows: loopback endpoint) of that engine's k-th process
  apiRequest, // ({ method, path, json }) -> { status, body }
  offered, // the voice models this app can start (enginelist.js offeredModels)
  launched = [], // the engines whose first process procs.up() started (Windows)
  pools, // more than one process per engine (GPU flavors)
  packages = null, // what voice models need installed first (enginepackages.js), or null
  freemem,
  now = Date.now,
  maxPerEngine = MAX_PER_ENGINE,
  minFreeRam = MIN_FREE_RAM_BYTES,
  healthyTimeoutMs = HEALTHY_TIMEOUT_MS,
  backoffMs = BACKOFF_MS,
  intervalMs = 3000,
  log = /** @type {(message: string) => void} */ (() => {}),
}) {
  const mine = Object.keys(ENGINES).filter((id) => alwaysRuns(id) || offered.includes(id));
  /** @type {EngineProcess[]} what was started here, in start order */
  const started = [];
  const noStartUntil = new Map(); // engine id -> when its first process may start again
  const exitedAt = new Map(); // engine id -> when its first process last exited by itself
  let noExtraUntil = 0;
  let extraExitedAt = -Infinity; // when an extra last exited by itself
  let stopped = false;
  let busy = false;
  const warmed = new Set(); // engines the api was asked to load ahead of time
  let again = false; // an engine answered during a round: do another
  let timer = null;
  const installer = createEnginePackages({ packages, apiRequest, now, retryMs: backoffMs, log });

  const of = (engineId) => started.filter((p) => p.engineId === engineId);
  const extrasOf = (engineId) => of(engineId).filter((p) => p.k > 1);
  const first = (engineId) => of(engineId).find((p) => p.k === 1);
  const firstRuns = (engineId) => launched.includes(engineId) || first(engineId)?.running === true;
  const forget = (p) => {
    const i = started.indexOf(p);
    if (i >= 0) started.splice(i, 1);
    return i >= 0;
  };

  /** The sockets the api should know for an engine, without `leaving`. */
  const socketsOf = (engineId, leaving = null) => [
    socketFor(engineId, 1),
    ...extrasOf(engineId)
      .filter((p) => p.running && p !== leaving)
      .map((p) => p.sock),
  ];
  const same = (a, b) => Array.isArray(b) && a.length === b.length && a.every((x, i) => x === b[i]);

  async function tellApi(engineId, sockets) {
    const r = await apiRequest({ method: "PUT", path: `/api/engines/${encodeURIComponent(engineId)}/pool`, json: { sockets } });
    if (r.status !== 200) throw new Error(`PUT pool of ${engineId} -> ${r.status}`);
  }

  // Ahead of time, and on the CPU only: whoever just reads keeps the
  // graphics card's memory. Once, so it isn't loaded again when it dies of that.
  async function warm(engineId) {
    if (warmed.has(engineId)) return;
    warmed.add(engineId);
    await apiRequest({ method: "POST", path: `/api/engines/${encodeURIComponent(engineId)}/load?cpu_only=true` });
  }

  // One that procs.up() started: its port is there before its slow imports, so
  // the window can open before it answers.
  async function warmLaunched(engineId) {
    const name = engineName(engineId);
    const ok = await procs.waitEngineHealthy(name, socketFor(engineId, 1), healthyTimeoutMs);
    if (stopped) return;
    if (ok) await warm(engineId);
    else log(`engines: ${name} didn't answer; not loaded ahead of time`);
  }

  function start(engineId, k, why) {
    const p = { engineId, k, name: engineName(engineId, k), sock: socketFor(engineId, k), running: false };
    log(`engines: starting ${p.name} (${why})`);
    procs.startExtra(specFor(engineId, p.name, p.sock));
    started.push(p);
    void untilHealthy(p).catch((err) => log(`engines: ${p.name}: ${err.message}`));
  }

  async function untilHealthy(p) {
    const ok = await procs.waitEngineHealthy(p.name, p.sock, healthyTimeoutMs);
    if (stopped || !started.includes(p)) return; // stopped meanwhile, on purpose
    if (ok) {
      p.running = true;
      again = true;
      if (p.k === 1 && alwaysRuns(p.engineId)) await warm(p.engineId).catch((err) => log(`engines: ${p.name}: ${err.message}`));
      await guardedTick(); // the api hears of an extra at once
      return;
    }
    log(`engines: ${p.name} didn't answer; trying again later`);
    backOff(p);
    // Off the list only once it is gone: its name and socket are in use.
    await procs.stopExtra(p.name).finally(() => forget(p));
  }

  function backOff(p) {
    if (p.k === 1) noStartUntil.set(p.engineId, now() + backoffMs);
    else noExtraUntil = now() + backoffMs;
  }

  /** Stops one process; the api lets go of it first. */
  async function stop(p, why) {
    log(`engines: stopping ${p.name} (${why})`);
    if (p.k > 1 && p.running) await tellApi(p.engineId, socketsOf(p.engineId, p));
    forget(p);
    await procs.stopExtra(p.name);
  }

  // Those that exited by themselves. One that never answered is
  // untilHealthy()'s.
  function forgetDead() {
    for (const p of started.filter((q) => q.running && !procs.isRunning(q.name))) {
      forget(p);
      if (p.k > 1) {
        // Replaced at once if there is still room for it, unless another one
        // stopped a moment ago: they could go on like that.
        if (now() - extraExitedAt < STEADY_MS) backOff(p);
        extraExitedAt = now();
        continue;
      }
      const before = exitedAt.get(p.engineId) ?? -Infinity;
      exitedAt.set(p.engineId, now());
      if (alwaysRuns(p.engineId) && now() - before >= STEADY_MS) {
        log(`engines: ${p.name} exited; starting it again`);
        continue;
      }
      log(`engines: ${p.name} exited; starting it again in ${Math.round(backoffMs / 1000)} s if it is still needed`);
      backOff(p);
    }
  }

  /** An engine's first process, unless it runs or failed a moment ago. */
  function startFirst(id, why) {
    if (!first(id) && now() >= (noStartUntil.get(id) || 0)) start(id, 1, why);
  }

  async function voiceModels(wanted) {
    const models = mine.filter((id) => !alwaysRuns(id));
    for (const id of models) {
      const p = first(id);
      // Extras go before it (below).
      if (p && !wanted.has(id) && extrasOf(id).length === 0) await stop(p, "not needed now");
    }
    const need = models.filter((id) => wanted.has(id));
    if (models.length === 0 || !(await installer.ready(need.length > 0))) return;
    for (const id of need) startFirst(id, "needed now");
  }

  async function extras(wanted, counts, sockets) {
    const count = (id) => (wanted.has(id) ? Math.max(1, Math.min(Number(counts?.[id]) || 1, maxPerEngine)) : 1);
    for (const id of mine) {
      if (wanted.has(id) && sockets?.[id] && !same(socketsOf(id), sockets[id])) {
        await tellApi(id, socketsOf(id));
        return; // its counts were made without knowing these
      }
    }
    // One at a time, so the api can see what each step did to the memory.
    // First of all an engine the queue has moved on from.
    const over = mine.filter((id) => extrasOf(id).length + 1 > count(id)).sort((a, b) => count(a) - count(b));
    if (over.length > 0) {
      const id = over[0];
      await stop(extrasOf(id).at(-1), `${count(id)} wanted`);
      return;
    }
    if (started.some((p) => p.k > 1 && !p.running) || now() < noExtraUntil) return;
    const grow = mine.find((id) => extrasOf(id).length + 1 < count(id) && firstRuns(id));
    if (!grow || freemem() < minFreeRam) return; // an engine process needs ~1.5 GB of RAM
    const used = new Set(of(grow).map((p) => p.k));
    let k = 2;
    while (used.has(k)) k++;
    start(grow, k, `${count(grow)} wanted`);
  }

  async function tick() {
    if (stopped || !active) return;
    forgetDead();
    for (const id of mine) if (alwaysRuns(id) && !launched.includes(id)) startFirst(id, "comes with Kotoba");
    const r = await apiRequest({ method: "GET", path: "/api/engines/processes" });
    if (r.status !== 200 || !r.body || !Array.isArray(r.body.engines)) return;
    if (stopped) return;
    const wanted = new Set(r.body.engines);
    await voiceModels(wanted);
    if (pools && !stopped) await extras(wanted, r.body.counts, r.body.sockets);
  }

  async function guardedTick() {
    if (busy) return;
    busy = true;
    try {
      do {
        again = false;
        await tick();
      } while (again && !stopped);
    } catch (err) {
      log(`engines: ${err && err.message ? err.message : err}`);
    } finally {
      busy = false;
    }
  }

  // Only Kokoro, started already, and only one of it (Windows): nothing to do here.
  const active = pools || offered.length > 0 || mine.some((id) => !launched.includes(id));

  return {
    tick: guardedTick,
    start() {
      for (const id of launched) void warmLaunched(id).catch((err) => log(`engines: ${id}: ${err.message}`));
      if (!active || timer) return;
      timer = setInterval(guardedTick, intervalMs);
      timer.unref?.();
      void guardedTick();
    },
    // Stop following the api; the processes themselves are stopped by
    // procs.down().
    stop() {
      stopped = true;
      installer.stop();
      if (timer) clearInterval(timer);
      timer = null;
    },
    running: () => started.filter((p) => p.running).map((p) => p.name),
  };
}

module.exports = { createEngines };
