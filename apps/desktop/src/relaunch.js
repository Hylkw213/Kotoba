// Starting Kotoba again after it quit: "Restart to update" and "Restart" for
// another speech engine.
//
// Electron's app.relaunch() doesn't work from an AppImage: its helper runs
// from the AppImage's own mount, which goes away together with Kotoba, before
// it has started anything. So there the system's shell waits for this process
// to end and then opens the AppImage (which may be a new one by then).
//
// No electron import; app, spawn and the environment are injected.
"use strict";

const fs = require("node:fs");
const os = require("node:os");

// Until the process is gone, or only its entry is left: a launcher that never
// collects its children would otherwise keep the new Kotoba from starting.
const WAIT = 'while kill -0 "$1" 2>/dev/null && ! grep -q "^State:.*Z" "/proc/$1/status" 2>/dev/null; do sleep 0.2; done; shift; exec "$@"';

// The environment without what the AppImage's own start added: entries in
// its mount, which is gone by then, and the variables naming it.
function cleanEnv(env) {
  const out = { ...env };
  const mount = env.APPDIR;
  for (const k of ["APPDIR", "APPIMAGE", "ARGV0", "OWD"]) delete out[k];
  if (!mount) return out;
  const inside = (p) => p === mount || p.startsWith(`${mount}/`);
  for (const [k, v] of Object.entries(out)) {
    if (typeof v !== "string" || !v.includes(mount)) continue;
    const rest = v.split(":").filter((p) => !inside(p)).join(":");
    if (rest) out[k] = rest;
    else delete out[k];
  }
  return out;
}

// Files and sockets of this process that a child would inherit (Chromium
// doesn't mark them all close-on-exec), above stdin/out/err. One of them in
// the mount would keep the old AppImage mounted, and on disk, for as long as
// the new Kotoba runs.
function inheritedFds(dir = "/proc/self") {
  const O_CLOEXEC = 0o2000000;
  const fds = [];
  try {
    for (const name of fs.readdirSync(`${dir}/fd`)) {
      if (Number(name) <= 2) continue;
      try {
        const flags = /^flags:\s*([0-7]+)$/m.exec(fs.readFileSync(`${dir}/fdinfo/${name}`, "utf8"));
        if (flags && !(parseInt(flags[1], 8) & O_CLOEXEC)) fds.push(Number(name));
      } catch {
        // closed meanwhile (the directory's own, for one)
      }
    }
  } catch {
    // no /proc: nothing to be done
  }
  return fds;
}

/**
 * Call just before quitting.
 * @param {object} deps
 * @param {{ relaunch: (opts: { args: string[] }) => void }} deps.app
 * @param {string[]} deps.args
 * @param {NodeJS.ProcessEnv} [deps.env]
 * @param {number} [deps.pid]
 * @param {number[]} [deps.fds]  what the child must not inherit
 * @param {(cmd: string, args: string[], opts: any) => any} [deps.spawn]
 */
function relaunch({ app, args, env = process.env, pid = process.pid, fds = undefined, spawn = require("node:child_process").spawn }) {
  if (process.platform === "win32" || !env.APPIMAGE) return app.relaunch({ args });
  // Each of them becomes /dev/null in the child ("ignore" leaves it as it is).
  const nothing = fs.openSync("/dev/null", "r+");
  /** @type {("ignore" | number)[]} */
  const stdio = ["ignore", "ignore", "ignore"];
  for (const fd of fds ?? inheritedFds()) stdio[fd] = nothing;
  const child = spawn("/bin/sh", ["-c", WAIT, "sh", String(pid), env.APPIMAGE, ...args], {
    detached: true,
    stdio: Array.from(stdio, (s) => s ?? "ignore"),
    cwd: os.homedir(), // not in the mount
    env: cleanEnv(env),
  });
  child.on("error", (err) => console.error("[kotoba] starting again failed:", err.message));
  child.unref();
  fs.closeSync(nothing);
}

module.exports = { relaunch, cleanEnv, inheritedFds };
