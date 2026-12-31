// A new install always starts on the CPU: its runtime is 0.6 GB instead of
// the 7 to 9 GB of a graphics card's, so someone new is reading within
// minutes. A graphics card that is there is offered from the second start on
// (GpuBanner.tsx, and Settings > Performance): its runtime is then installed
// next to the CPU's while Kotoba keeps working, and used from the next start.
// The same goes for who uses the card already, after an update that needs other
// packages (src/startplan.js): that isn't asked again.
//
// In settings.json: `gpuOffer: true` until the user has answered;
// `gpuDownload: "rocm" | "cuda"` while its runtime is being installed, so a
// download that quitting or a lost connection cut off carries on at the next start (runtime.js
// gc() leaves its files alone then).
//
// No electron import; everything is injected, for `node --test`.
"use strict";

const { GPU_FLAVORS } = require("./gpu");

const NAMES = { rocm: "AMD", cuda: "NVIDIA" };

// Whether this start is a new user's first, on a computer with a graphics
// card: then it goes to the CPU. Returns what to save in settings.json, or null.
/** @param {{ settings: Record<string, any>, hadLibrary: boolean, hadRuntime: boolean, flavor: string, env?: NodeJS.ProcessEnv }} start */
function firstStartOnCpu({ settings, hadLibrary, hadRuntime, flavor, env = {} }) {
  const isNew = !hadLibrary && !hadRuntime && settings.computeDevice === undefined && settings.preferCpu === undefined;
  if (!isNew || env.KOTOBA_FLAVOR || flavor === "cpu") return null;
  return { computeDevice: "cpu", gpuOffer: true };
}

// The flavor being installed that a start on `active` keeps the files of (and
// goes on with), or null: also when that card isn't there any more.
/** @param {{ installing?: string, active: string, detected: string }} start */
function keptDownload({ installing, active, detected }) {
  const card = detected === "rocm-no-access" ? "rocm" : detected;
  return active === "cpu" && installing && installing === card ? installing : null;
}

/**
 * @param {{
 *   detect: () => string,
 *   help: (flavor: string) => { detail: string, command: string } | null,
 *   createRuntime: (flavor: string, signal?: AbortSignal) => { isReady: () => boolean, install: Function, setupBytes: number },
 *   readSettings: () => Record<string, any>,
 *   writeSettings: (patch: Record<string, any>) => void,
 *   explain: (err: Error) => string,
 *   onChange?: (state: Record<string, any>) => void,
 *   log?: (message: string) => void,
 * }} deps
 * `detect`: the flavor this computer's card would get ("cpu": none).
 * `createRuntime`: its processes stop with `signal`.
 * `help`: what has to be done first before Kotoba can use it, or null.
 */
function createGpuSetup({ detect, help, createRuntime, readSettings, writeSettings, explain, onChange = () => {}, log = () => {} }) {
  let abort = /** @type {AbortController | null} */ (null);
  let running = Promise.resolve();
  let quitting = false;
  const sizes = new Map(); // state() is asked for with every bit of progress
  const gb = (flavor) => {
    if (!sizes.has(flavor)) sizes.set(flavor, Math.round(createRuntime(flavor).setupBytes / 1e9));
    return sizes.get(flavor);
  };
  // idle | downloading | ready | error
  let now = /** @type {Record<string, any>} */ ({ phase: "idle" });

  function tell(next) {
    now = next;
    if (!quitting) onChange(state());
  }

  // null: no graphics card to use, or it is in use already.
  function state() {
    const flavor = detect();
    if (flavor === "cpu") return null;
    const kind = flavor === "rocm-no-access" ? "rocm" : flavor;
    return {
      name: NAMES[kind],
      gb: gb(kind),
      // Asked once, and not in the very first minutes.
      offer: readSettings().gpuOffer === true,
      ...now,
    };
  }

  async function start() {
    if (quitting || abort || now.phase === "ready") return;
    const flavor = detect();
    if (flavor === "cpu") return;
    const first = help(flavor);
    if (first) return tell({ phase: "error", error: first.detail, command: first.command });
    writeSettings({ gpuOffer: undefined, gpuDownload: flavor });
    const mine = new AbortController();
    abort = mine;
    tell({ phase: "downloading", fraction: 0, detail: "" });
    // One that was just cancelled can still be busy with its last step.
    running = running.then(() => (mine.signal.aborted ? undefined : install(flavor, mine)));
    await running;
  }

  async function install(flavor, mine) {
    log(`graphics card: installing the ${flavor} runtime`);
    try {
      const runtime = createRuntime(flavor, mine.signal);
      if (!runtime.isReady()) {
        await runtime.install({
          signal: mine.signal,
          onProgress: ({ fraction, detail }) => {
            if (!mine.signal.aborted) tell({ phase: "downloading", fraction, detail });
          },
        });
      }
      if (mine.signal.aborted) return;
      // A card picked in Settings stays the one that is picked.
      const picked = GPU_FLAVORS.includes(readSettings().computeDevice);
      writeSettings({ ...(picked ? {} : { computeDevice: "auto" }), preferCpu: undefined, gpuDownload: undefined });
      log("graphics card: ready, used from the next start");
      tell({ phase: "ready" });
    } catch (err) {
      if (mine.signal.aborted) return;
      log(`graphics card: ${err.message}`);
      // `gpuDownload` stays: what is in is kept, and the next start goes on.
      tell({ phase: "error", error: explain(err) });
    } finally {
      if (abort === mine) abort = null;
    }
  }

  return {
    state,
    start,
    /** After a start on the CPU: goes on with a download that was cut off. */
    resume() {
      if (readSettings().gpuDownload) void start();
    },
    /** "Not now": not offered again; Settings > Performance still has it. */
    later() {
      writeSettings({ gpuOffer: undefined });
      tell(now);
    },
    /** The user doesn't want it after all (or picked a device in Settings). */
    cancel() {
      if (now.phase === "idle" && !readSettings().gpuDownload) return;
      abort?.abort();
      abort = null;
      // On the CPU from now on, or the next start would begin again.
      writeSettings({ gpuDownload: undefined, computeDevice: "cpu", preferCpu: undefined });
      tell({ phase: "idle" });
    },
    /** Kotoba is closing: the download stops, and carries on next time. */
    stop() {
      quitting = true;
      abort?.abort();
    },
  };
}

module.exports = { createGpuSetup, firstStartOnCpu, keptDownload };
