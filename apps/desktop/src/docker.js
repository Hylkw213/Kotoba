// Docker CLI discovery + daemon status. No `electron` import (see
// package README) -- this runs under plain `node --test`. Every function
// that shells out takes an optional trailing `runFn`, defaulting to the
// real `run()` below, so tests can substitute a fake that never spawns a
// process.
"use strict";

const { spawn } = require("node:child_process");
const fs = require("node:fs/promises");
const { constants: fsConstants } = require("node:fs");
const path = require("node:path");

// Spawns `cmd args`, streaming combined stdout+stderr lines to `onLine` as
// they arrive (docker compose progress output is line-oriented but not
// always newline-terminated between flushes) while also collecting the
// full output for error messages. Never rejects -- a spawn error (e.g. the
// binary doesn't exist) resolves like a failed process instead, so callers
// have one code path for "ran and failed" and "couldn't run at all".
function run(cmd, args, { env, cwd, onLine } = {}) {
  return new Promise((resolve) => {
    let child;
    try {
      child = spawn(cmd, args, {
        cwd,
        env: env ? { ...process.env, ...env } : process.env,
      });
    } catch (err) {
      resolve({ code: -1, out: String(err) });
      return;
    }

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
    child.on("error", (err) => resolve({ code: -1, out: out + String(err) }));
    child.on("close", (code) => {
      if (onLine && buf) onLine(buf);
      resolve({ code, out });
    });
  });
}

// Path of the `docker` CLI on PATH, or null. Scans PATH directly (rather
// than shelling out to `which`, which isn't guaranteed present on a
// minimal distro) so this needs no injected runner.
async function findDocker() {
  const dirs = (process.env.PATH || "").split(path.delimiter);
  for (const dir of dirs) {
    if (!dir) continue;
    const candidate = path.join(dir, "docker");
    try {
      await fs.access(candidate, fsConstants.X_OK);
      return candidate;
    } catch {
      // not here -- keep looking
    }
  }
  return null;
}

// "no-permission" means the socket exists but this user isn't in the
// `docker` group -- `docker info` fails with a permission-denied message
// rather than a connection error, which is how we tell it apart from the
// daemon simply not running.
async function daemonStatus(docker, runFn = run) {
  const { code, out } = await runFn(docker, ["info"]);
  if (code === 0) return "running";
  if (/permission denied/i.test(out)) return "no-permission";
  return "stopped";
}

// `pkexec` pops a graphical password prompt; resolves false if it's
// missing (spawn error, via run()'s -1 code) or the user cancels/it fails
// (pkexec's own nonzero exit for either case) -- both are "couldn't start
// it this way, fall back to telling the user how".
async function startDaemon(runFn = run) {
  const { code } = await runFn("pkexec", ["systemctl", "start", "docker"]);
  return code === 0;
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

// Polls daemonStatus() until it reports "running" or timeoutMs elapses,
// reporting every observed status to onStatus (splash screen text) along
// the way. Always checks at least once, even if timeoutMs is 0.
async function waitForDaemon(docker, timeoutMs, onStatus, runFn = run, pollMs = 1000) {
  const until = Date.now() + timeoutMs;
  while (true) {
    const status = await daemonStatus(docker, runFn);
    if (onStatus) onStatus(status);
    if (status === "running") return true;
    if (Date.now() >= until) return false;
    await sleep(Math.min(pollMs, until - Date.now()));
  }
}

async function composeAvailable(docker, runFn = run) {
  const { code } = await runFn(docker, ["compose", "version"]);
  return code === 0;
}

// --- What to tell the user when Docker isn't usable -------------------
// Pure functions (no fs, no spawn) so the wording is unit-tested; main.js
// reads /etc/os-release and shows these on the splash screen. The Arch
// wording matches the AUR package's post-install message
// (packaging/aur/kotoba-audiobooks-bin.install).

const ROOTLESS_DOCS_URL = "https://docs.docker.com/engine/security/rootless/";

// /etc/os-release text -> { ID: "arch", ID_LIKE: "...", ... }.
function parseOsRelease(text) {
  const fields = {};
  for (const line of String(text || "").split("\n")) {
    const m = line.match(/^([A-Z_]+)=(.*)$/);
    if (m) fields[m[1]] = m[2].replace(/^"|"$/g, "");
  }
  return fields;
}

// The command that installs Docker Engine + the Compose plugin and starts
// the daemon (now and at boot) on this distro. Best effort: an unknown
// distro gets a docs link, never a dead end.
function installInstructions(osRelease = {}) {
  const { ID = "", ID_LIKE = "" } = osRelease;
  const id = `${ID} ${ID_LIKE}`.toLowerCase();
  if (id.includes("arch")) {
    return "sudo pacman -S --needed docker docker-compose && sudo systemctl enable --now docker";
  }
  if (id.includes("fedora") || id.includes("rhel")) {
    return "sudo dnf install -y moby-engine docker-compose-plugin && sudo systemctl enable --now docker";
  }
  if (id.includes("debian") || id.includes("ubuntu")) {
    return "sudo apt install -y docker.io docker-compose-v2 && sudo systemctl enable --now docker";
  }
  return "See https://docs.docker.com/engine/install/ for your distribution, then enable and start the docker service.";
}

// For daemonStatus() === "no-permission". The simple fix comes first, but
// the detail says plainly what it costs, and names the alternative.
function permissionHelp() {
  return {
    command: "sudo usermod -aG docker $USER",
    detail:
      "Your user account isn't in the `docker` group yet. Adding it (the command below, then log out " +
      "and back in) is the simple fix, but be aware that membership in the docker group is effectively " +
      "root access on this computer: anything you run can use Docker to take over the system. " +
      `If you'd rather not, set up rootless Docker instead: ${ROOTLESS_DOCS_URL}`,
  };
}

module.exports = {
  ROOTLESS_DOCS_URL,
  parseOsRelease,
  installInstructions,
  permissionHelp,
  run,
  findDocker,
  daemonStatus,
  startDaemon,
  waitForDaemon,
  composeAvailable,
};
