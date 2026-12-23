// Voice model engines (ADR 0038): Kitten TTS, Zonos 3 and VoxCPM2, next to
// the always-running Kokoro. The user downloads them in Settings; there is
// no on/off. The api decides which engines should run now: a model's engine
// runs while it downloads, while something needs it (a book being prepared,
// a sample, reading) and for a while after (services/voice_models.py
// IDLE_STOP_S). This module follows that list (`GET /api/engines/processes`
// -> { engines: [...] }) and owns the processes: every `intervalMs` it
// starts the engines the api wants and stops the others. Each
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
// On a CPU these models need packages the small base runtime doesn't have
// (`packages`, runtime.js createModelPackages, ADR 43). They are installed
// the first time a model is needed, before its engine starts; the api hears how
// far it is (PUT /api/engines/packages) and shows it in Settings.
//
// An engine that exits on its own is started again after a pause
// (`RESTART_BACKOFF_MS`), as long as the api still wants it. Nothing is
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
const REPORT_EVERY_MS = 1000;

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
  apiRequest, // ({ method, path, json }) -> { status, body }
  packages = null, // { isReady, install, downloadMb }, or null: nothing to install
  offered, // offeredModels(...)
  now = Date.now,
  healthyTimeoutMs = HEALTHY_TIMEOUT_MS,
  restartBackoffMs = RESTART_BACKOFF_MS,
  intervalMs = 3000,
  log = /** @type {(message: string) => void} */ (() => {}),
}) {
  const started = new Set(); // engine ids whose process we started
  const noStartUntil = new Map();
  let stopped = false;
  let busy = false;
  let timer = null;
  const nameOf = (id) => `engine-${id}`;
  let installing = null; // AbortController while `packages` are being installed
  let reportedReady = null; // what the api was last told
  let noInstallUntil = 0;

  async function report(json) {
    const r = await apiRequest({ method: "PUT", path: "/api/engines/packages", json });
    return r.status === 204;
  }

  // Not awaited by tick(): turning the model off again must still be seen.
  async function installPackages() {
    const abort = new AbortController();
    installing = abort;
    const missing = { download_mb: packages.downloadMb };
    let last = 0;
    log("voice models: installing the packages they need");
    try {
      await report({ ...missing, pct: 0 });
      await packages.install({
        signal: abort.signal,
        onProgress: ({ fraction }) => {
          if (now() - last < REPORT_EVERY_MS || abort.signal.aborted) return;
          last = now();
          report({ ...missing, pct: Math.round(fraction * 1000) / 10 }).catch(() => {});
        },
      });
      log("voice models: packages installed");
    } catch (err) {
      const stoppedByUs = abort.signal.aborted;
      if (!stoppedByUs) {
        log(`voice models: couldn't install the packages: ${err.message}`);
        noInstallUntil = now() + restartBackoffMs;
      }
      if (!stopped) {
        await report({ ...missing, error: stoppedByUs ? null : "Couldn't install what this voice model needs. Check your internet connection and free disk space." }).catch(() => {});
      }
    } finally {
      installing = null;
      reportedReady = null;
    }
  }

  // True once the models' packages are there. Tells the api when that
  // changes, and starts installing them if a model's engine is wanted.
  async function packagesReady(wanted) {
    if (!packages) return true;
    if (installing) {
      if (wanted.size === 0) installing.abort();
      return false;
    }
    const ready = packages.isReady();
    if (ready !== reportedReady && (ready || now() >= noInstallUntil)) {
      if (await report({ download_mb: ready ? 0 : packages.downloadMb })) reportedReady = ready;
    }
    if (!ready && wanted.size > 0 && now() >= noInstallUntil) void installPackages();
    return ready;
  }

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
        log(`voice models: stopping ${nameOf(id)} (not needed now)`);
        started.delete(id);
        await procs.stopExtra(nameOf(id));
      }
    }
    if (!(await packagesReady(wanted))) return;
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
      installing?.abort();
      if (timer) clearInterval(timer);
      timer = null;
    },
    running: () => [...started],
  };
}

module.exports = { createVoiceModels, offeredModels, engineModule, MODULES };
