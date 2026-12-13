// Voice model engines (ADR 0038): Kitten TTS, Zonos 3 and VoxCPM2, next to
// the always-running Kokoro. The user turns them on in Settings; the api
// keeps that list (`GET /api/engines/processes` -> { engines: [...] }) and
// this module owns the processes: every `intervalMs` it starts the engine
// of a model that was turned on and stops one that was turned off. Each
// runs `python -m common.run` with its own ENGINE_MODULE on its own socket
// (paths.js `modelSocks`); the api reaches it through ENGINE_UDS_<ID>, set
// at launch for every model offered here (src/procs.js processSpecs).
//
// Which models this app can start depends on the platform: on Windows only
// Kokoro runs so far (its engines get loopback ports the api learns at
// launch). That list goes to the api as KOTOBA_ENGINES; the api adds the
// device rule (a `gpu_only` model in engines.yaml, VoxCPM2 today, needs a
// GPU) and is the one place that decides: a model it can't run gets no
// process here (it never appears in /api/engines/processes) and is listed
// in Settings as unavailable, with the reason.
//
// An engine that exits on its own is started again after a pause
// (`RESTART_BACKOFF_MS`), as long as its model is still on. Nothing is
// injected from Electron: tests drive `tick()`.
"use strict";

const MODULES = {
  kokoro: "engine_kokoro.engine",
  kitten: "engine_kitten.engine",
  zonos: "engine_zonos.engine",
  voxcpm: "engine_voxcpm.engine",
};
const RESTART_BACKOFF_MS = 30_000;
const HEALTHY_TIMEOUT_MS = 180_000;

// The voice models this app can start on this platform (Kokoro not
// included). Device limits are the api's (engines.yaml `gpu_only`).
function offeredModels({ platform = process.platform } = {}) {
  if (platform === "win32") return [];
  return Object.keys(MODULES).filter((id) => id !== "kokoro");
}

function engineModule(engineId) {
  const m = MODULES[engineId];
  if (!m) throw new Error(`unknown engine ${engineId}`);
  return m;
}

function createVoiceModels({
  procs,
  specFor, // (engineId, name, sock) -> process spec (src/procs.js engineSpec)
  socketFor, // (engineId) -> socket path
  apiRequest, // ({ method, path }) -> { status, body }
  offered, // offeredModels(...)
  now = Date.now,
  healthyTimeoutMs = HEALTHY_TIMEOUT_MS,
  restartBackoffMs = RESTART_BACKOFF_MS,
  intervalMs = 3000,
  log = () => {},
}) {
  const started = new Set(); // engine ids whose process we started
  const noStartUntil = new Map();
  let stopped = false;
  let busy = false;
  let timer = null;
  const nameOf = (id) => `engine-${id}`;

  async function tick() {
    if (stopped || offered.length === 0) return;
    for (const id of [...started]) {
      if (!procs.isRunning(nameOf(id))) {
        started.delete(id);
        log(`voice models: ${nameOf(id)} exited; starting it again in ${Math.round(restartBackoffMs / 1000)} s`);
        noStartUntil.set(id, now() + restartBackoffMs);
      }
    }
    const r = await apiRequest({ method: "GET", path: "/api/engines/processes" });
    if (r.status !== 200 || !r.body || !Array.isArray(r.body.engines)) return;
    const wanted = new Set(r.body.engines.filter((id) => offered.includes(id)));

    for (const id of [...started]) {
      if (!wanted.has(id)) {
        log(`voice models: stopping ${nameOf(id)} (turned off)`);
        started.delete(id);
        await procs.stopExtra(nameOf(id));
      }
    }
    for (const id of wanted) {
      if (started.has(id) || now() < (noStartUntil.get(id) || 0)) continue;
      const name = nameOf(id);
      const sock = socketFor(id);
      log(`voice models: starting ${name}`);
      started.add(id);
      procs.startExtra(specFor(id, name, sock));
      const ok = await procs.waitEngineHealthy(name, sock, healthyTimeoutMs);
      if (stopped) return;
      if (!ok) {
        log(`voice models: ${name} didn't answer; trying again later`);
        started.delete(id);
        noStartUntil.set(id, now() + restartBackoffMs);
        await procs.stopExtra(name);
      }
    }
  }

  async function guardedTick() {
    if (busy) return;
    busy = true;
    try {
      await tick();
    } catch (err) {
      log(`voice models: ${err && err.message ? err.message : err}`);
    } finally {
      busy = false;
    }
  }

  return {
    tick,
    start() {
      if (offered.length === 0 || timer) return;
      timer = setInterval(guardedTick, intervalMs);
      timer.unref?.();
    },
    // Stop reconciling; the processes themselves are stopped by procs.down().
    stop() {
      stopped = true;
      if (timer) clearInterval(timer);
      timer = null;
    },
    running: () => [...started],
  };
}

module.exports = { createVoiceModels, offeredModels, engineModule, MODULES };
