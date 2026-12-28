// The engines this app can run, and what each of their processes is called.
// The one place that lists them: paths.js makes the sockets from it, procs.js
// the process specs, engines.js decides from it what it may start.
"use strict";

// `atLaunch`: its first process starts together with the api and stops with
// it (procs.js processSpecs), so there is a voice the moment the window
// opens; without it the app can't work. The others are voice models
// (ADR 0038): their processes come and go with what the api needs.
const ENGINES = {
  kokoro: { module: "engine_kokoro.engine", atLaunch: true },
  kitten: { module: "engine_kitten.engine" },
  zonos: { module: "engine_zonos.engine" },
  voxcpm: { module: "engine_voxcpm.engine" },
};

// Processes of one engine at most (the api's MAX_POOL_SIZE).
const MAX_PER_ENGINE = 24;

const startsAtLaunch = (engineId) => ENGINES[engineId]?.atLaunch === true;

function engineModule(engineId) {
  const e = ENGINES[engineId];
  if (!e) throw new Error(`unknown engine ${engineId}`);
  return e.module;
}

// The `k`-th process (from 1) of an engine: its log is `<name>.log`, its
// socket `<name>.sock`. Kokoro's have no id in them: they are older than the
// other engines, and failure reports name engine.log.
function engineName(engineId, k = 1) {
  const first = engineId === "kokoro" ? "engine" : `engine-${engineId}`;
  return k === 1 ? first : `${first}-${k}`;
}

// The voice models this app can start on this platform. Windows has only
// Kokoro so far (its engines get loopback ports the api learns at launch).
// What the device can't run is the api's to say (engines.yaml `gpu_only`).
function offeredModels({ platform = process.platform } = {}) {
  if (platform === "win32") return [];
  return Object.keys(ENGINES).filter((id) => !startsAtLaunch(id));
}

module.exports = { ENGINES, MAX_PER_ENGINE, engineModule, engineName, offeredModels, startsAtLaunch };
