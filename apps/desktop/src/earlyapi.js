// The api that build/launcher.sh started together with Electron (ADR 0057).
// It has loaded its code and waits on a socket for what to run; this gives it
// that, and from then on it is to src/procs.js the process it would otherwise
// have spawned. Without one (dev mode, Windows, a retry, another Python than
// last time) the api is spawned as ever.
"use strict";

const fs = require("node:fs");
const net = require("node:net");
const path = require("node:path");
const { EventEmitter } = require("node:events");
const { PassThrough } = require("node:stream");

const LAST_PYTHON = "last-python"; // in the runtime dir; build/launcher.sh reads it
const GONE_POLL_MS = 2000;

/** What the launcher said it started, or null. Takes it out of `env`: it is
 * for this one start, and not for the programs Kotoba runs.
 * @param {NodeJS.ProcessEnv} env */
function fromLauncher(env) {
  const socket = env.KOTOBA_EARLY_API;
  const pid = Number(env.KOTOBA_EARLY_API_PID);
  const python = env.KOTOBA_EARLY_API_PYTHON;
  for (const k of ["KOTOBA_EARLY_API", "KOTOBA_EARLY_API_PID", "KOTOBA_EARLY_API_PYTHON"]) delete env[k];
  return socket && python && Number.isInteger(pid) && pid > 1 ? { socket, pid, python } : null;
}

/** Connects to it. Resolves to null when it isn't there.
 * @param {{ socket: string, pid: number, python: string } | null} early */
function connect(early) {
  if (!early) return Promise.resolve(null);
  return new Promise((resolve) => {
    const conn = net.connect(early.socket);
    conn.once("error", () => resolve(null));
    conn.once("connect", () => {
      fs.rmSync(early.socket, { force: true });
      conn.removeAllListeners("error");
      conn.on("error", () => {}); // "close" follows
      resolve({ conn, pid: early.pid, python: early.python });
    });
  });
}

/** A `spawn` for src/procs.js that hands the first start of the api to the
 * early one, if that runs the right Python, and leaves the rest to `spawn`.
 * Its output and its end come over the connection; what it exited with isn't
 * known (null).
 * @param {{ conn: import("node:net").Socket, pid: number, python: string } | null} early
 * @param {{ spawn: Function, isAlive: (pid: number) => boolean, pollMs?: number }} deps */
function spawnWith(early, { spawn, isAlive, pollMs = GONE_POLL_MS }) {
  let left = early;
  return (cmd, args, opts) => {
    if (!left || args[1] !== "app.serve") return spawn(cmd, args, opts);
    const { conn, pid, python } = left;
    left = null;
    if (cmd !== python || conn.destroyed) {
      conn.destroy(); // it goes away
      return spawn(cmd, args, opts);
    }
    const child = Object.assign(new EventEmitter(), { pid, stdout: new PassThrough(), stderr: new PassThrough() });
    let gone = false;
    const end = () => {
      if (gone) return;
      gone = true;
      clearInterval(poll);
      child.stdout.end();
      child.stderr.end();
      child.emit("exit", null, null);
      setImmediate(() => child.emit("close", null, null));
    };
    // A process it started may keep the connection open after it.
    const poll = setInterval(() => {
      if (!isAlive(pid)) end();
    }, pollMs);
    poll.unref();
    conn.on("data", (chunk) => {
      if (!gone) child.stdout.write(chunk);
    });
    conn.on("close", end);
    conn.write(`${JSON.stringify({ args: args.slice(2), env: opts.env })}\n`);
    return child;
  };
}

/** For the launcher's next start. Only a start that worked calls this.
 * @param {string} runtimeDir
 * @param {string} python */
function remember(runtimeDir, python) {
  const file = path.join(runtimeDir, LAST_PYTHON);
  try {
    if (fs.existsSync(file) && fs.readFileSync(file, "utf8") === `${python}\n`) return;
    fs.writeFileSync(`${file}.new`, `${python}\n`);
    fs.renameSync(`${file}.new`, file);
  } catch (err) {
    console.warn(`[kotoba] couldn't note the Python for the next start: ${err.message}`);
  }
}

module.exports = { fromLauncher, connect, spawnWith, remember, LAST_PYTHON };
