// Child-process helpers shared by src/runtime.js and src/hostdeps.js. No
// `electron` import -- this runs under plain `node --test`.
"use strict";

const { spawn } = require("node:child_process");
const fs = require("node:fs/promises");
const { constants: fsConstants } = require("node:fs");
const path = require("node:path");

// Spawns `cmd args`, streaming combined stdout+stderr lines to `onLine` as
// they arrive (uv's progress output is line-oriented but not always
// newline-terminated between flushes) while also collecting the full
// output for error messages. Never rejects -- a spawn error (e.g. the
// binary doesn't exist) resolves like a failed process instead, so callers
// have one code path for "ran and failed" and "couldn't run at all".
//
// Every live child is tracked in `live` so shutdown can kill it (killAll):
// they aren't detached, but nothing else would stop a multi-minute uv
// install once the app quits. A child killed that way resolves like any
// failed process (code null/signal exit) with `killed: true`.
// `spawn` is injectable for tests.
const live = new Set();

/**
 * @param {string} cmd
 * @param {string[]} args
 * `signal`: aborting it stops the process.
 * @param {{ signal?: AbortSignal, env?: NodeJS.ProcessEnv, cwd?: string, onLine?: (line: string) => void, onSpawn?: (child: import("node:child_process").ChildProcess) => void, spawn?: typeof spawn }} [options]
 * @returns {Promise<{ code: number | null, out: string, killed?: boolean }>}
 */
function run(cmd, args, { signal, env, cwd, onLine, onSpawn, spawn: spawnFn = spawn } = {}) {
  return new Promise((resolve) => {
    if (signal?.aborted) return resolve({ code: -1, out: "stopped", killed: true });
    let child;
    try {
      child = spawnFn(cmd, args, {
        cwd,
        env: env ? { ...process.env, ...env } : process.env,
        // Windows: no console window flashing up for uv/python/tesseract.
        windowsHide: true,
      });
    } catch (err) {
      resolve({ code: -1, out: String(err) });
      return;
    }
    const entry = { child, killed: false };
    live.add(entry);
    const stop = () => {
      entry.killed = true;
      child.kill("SIGTERM");
    };
    signal?.addEventListener("abort", stop, { once: true });
    if (onSpawn) onSpawn(child);

    let out = "";
    let buf = "";
    const onData = (chunk) => {
      const text = chunk.toString();
      out += text;
      if (!onLine) return;
      buf += text;
      const lines = buf.split(/\r?\n/);
      buf = lines.pop();
      for (const line of lines) onLine(line);
    };
    child.stdout.on("data", onData);
    child.stderr.on("data", onData);
    child.on("error", (err) => {
      live.delete(entry);
      signal?.removeEventListener("abort", stop);
      resolve({ code: -1, out: out + String(err), killed: entry.killed });
    });
    child.on("close", (code) => {
      live.delete(entry);
      signal?.removeEventListener("abort", stop);
      if (onLine && buf) onLine(buf);
      resolve({ code, out, killed: entry.killed });
    });
  });
}

// Stops every run() child still alive: SIGTERM first (lets uv clean up its
// partial venv), then SIGKILL for anything still around after `graceMs`.
// Resolves once all of them have exited (or been SIGKILLed). Call from
// shutdown(); never rejects.
/** @returns {Promise<void>} */
function killAll({ graceMs = 2000 } = {}) {
  const entries = [...live];
  if (!entries.length) return Promise.resolve();
  return new Promise((resolve) => {
    const signal = (e, sig) => {
      try {
        e.child.kill(sig);
      } catch {
        // already gone
      }
    };
    for (const e of entries) {
      e.killed = true;
      signal(e, "SIGTERM");
    }
    const timer = setTimeout(() => {
      for (const e of live) signal(e, "SIGKILL");
      resolve();
    }, graceMs);
    const poll = setInterval(() => {
      if (live.size === 0) {
        clearTimeout(timer);
        clearInterval(poll);
        resolve();
      }
    }, 25);
    // Both stay referenced: they're cleared as soon as this resolves, at
    // most graceMs from now, and an unref'd pair let the event loop end
    // before the promise could resolve (no other work pending).
    setTimeout(() => clearInterval(poll), graceMs + 50).unref?.();
  });
}

// Absolute path of `name` on PATH, or null. Scans PATH directly (rather
// than shelling out to `which`, which isn't guaranteed present on a
// minimal distro). On Windows `name` gets each PATHEXT extension (.EXE,
// .CMD, ...) and PATH is split on ";".
async function which(name, envPath = process.env.PATH, { platform = process.platform, pathExt = process.env.PATHEXT } = {}) {
  const win = platform === "win32";
  const sep = win ? ";" : ":";
  const exts = win ? (pathExt || ".EXE;.CMD;.BAT;.COM").split(";").filter(Boolean) : [""];
  for (const dir of (envPath || "").split(sep)) {
    if (!dir) continue;
    for (const ext of exts) {
      const candidate = path.join(dir, name + ext);
      try {
        await fs.access(candidate, win ? fsConstants.F_OK : fsConstants.X_OK);
        return candidate;
      } catch {
        // not here -- keep looking
      }
    }
  }
  return null;
}

module.exports = { run, which, killAll };
