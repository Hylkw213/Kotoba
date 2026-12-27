#!/usr/bin/env node
// Worktree hub (`just hub`, issue #300): every Kotoba worktree's version of
// the app in the browser, one address each.
//
//   http://localhost:7000             the list of worktrees: start, stop, open,
//                                     what changed, logs, data
//   http://<name>.localhost:7000      that worktree's app
//   http://<name>.localhost:7000/__hub/phone
//                                     its phone app, on a shared Android
//                                     emulator (phone.mjs, issue #343)
//   http://first-start.<name>.localhost:7000
//                                     that app as a new user meets it
//                                     (first-start.mjs)
//
// For each started worktree the hub runs its api (`uvicorn --reload`, from
// the desktop app's Python runtime in ~/.local/share/kotoba/runtime) and its
// Vite dev server (HMR), and proxies <name>.localhost to them: /api/* to the
// api, the rest (and the HMR websocket) to Vite. One Kokoro engine, run from
// the main checkout, serves every api, and so does one engine per voice
// model a worktree needs right now (see "the voice model engines"). Each worktree keeps its own data
// folder under ~/.local/state/kotoba-hub/<name>/, and each address is its
// own browser origin, so localStorage doesn't mix either.
//
// Dev tool only: binds 127.0.0.1 / ::1, answers only Host headers it serves,
// and refuses changes from other origins. No dependencies beyond node.

import http from "node:http";
import net from "node:net";
import fs from "node:fs";
import fsp from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { spawn, execFile } from "node:child_process";
import { createHash } from "node:crypto";
import { promisify } from "node:util";
import { fileURLToPath } from "node:url";
import {
  parseWorktrees, nameFor, uniqueNames, assignSlots, portsFor, routeHost,
  originAllowed, issueFromBranch, sessionInfo, worktreeForPath, normalizeBrief, testState, whoseMove,
  issuesIn, bareSubject, seededBooks, seededText, packageNames, VOICE_MODELS, modelPorts, wantedModels,
} from "./lib.mjs";
import { createPhone } from "./phone.mjs";
import { createFirstStart } from "./first-start.mjs";

const run = promisify(execFile);
const HERE = path.dirname(fileURLToPath(import.meta.url));
const HUB_PORT = Number(process.env.KOTOBA_HUB_PORT || 7000);
const PORT_BASE = Number(process.env.KOTOBA_HUB_PORT_BASE || HUB_PORT + 100);
const ENGINE_PORT = Number(process.env.KOTOBA_HUB_ENGINE_PORT || HUB_PORT + 99);
const MODEL_PORTS = modelPorts(ENGINE_PORT);
const HOME = os.homedir();
const STATE = path.join(process.env.XDG_STATE_HOME || path.join(HOME, ".local/state"), "kotoba-hub");
const KOTOBA_SHARE = path.join(process.env.XDG_DATA_HOME || path.join(HOME, ".local/share"), "kotoba");
const MODELS = path.join(KOTOBA_SHARE, "models");
const REAL_DATA = path.join(KOTOBA_SHARE, "data");
const TRANSCRIPTS = path.join(HOME, ".claude/projects");
// Worktrees under these are build checkouts, not anyone's work.
const SKIP_PREFIXES = [path.join(HOME, ".cache") + "/"];

fs.mkdirSync(STATE, { recursive: true });
const log = (...a) => console.log(`[hub ${new Date().toLocaleTimeString()}]`, ...a);

// ---------------------------------------------------------------- python

function findPython() {
  if (process.env.KOTOBA_HUB_PYTHON) return process.env.KOTOBA_HUB_PYTHON;
  const dir = path.join(KOTOBA_SHARE, "runtime");
  let best = null;
  for (const e of fs.existsSync(dir) ? fs.readdirSync(dir) : []) {
    const py = path.join(dir, e, "bin/python");
    if (!e.startsWith("venv-") || !fs.existsSync(py)) continue;
    const mtime = fs.statSync(path.join(dir, e)).mtimeMs;
    if (!best || mtime > best.mtime) best = { py, mtime };
  }
  return best?.py ?? null;
}
const PYTHON = findPython();

// ------------------------------------------------------------- worktrees

const repoRoot = (await run("git", ["-C", HERE, "rev-parse", "--show-toplevel"])).stdout.trim();
let worktrees = []; // [{ name, path, branch, head, detached, ports }]
let mainPath = repoRoot;
const slotsFile = path.join(STATE, "slots.json");
let slots = readJson(slotsFile, {});

function readJson(file, fallback) {
  try { return JSON.parse(fs.readFileSync(file, "utf8")); } catch { return fallback; }
}

// "main" in the hub is the latest main from GitHub, in a checkout of the
// hub's own (the repo's main checkout is often behind, and other sessions
// work in it). Brought up to origin/main whenever it starts, and with the
// Update button.
const LATEST = path.join(STATE, "checkouts", "main");

async function ensureLatestCheckout() {
  if (fs.existsSync(path.join(LATEST, ".git"))) return;
  await run("git", ["-C", repoRoot, "fetch", "-q", "origin", "main"]);
  await run("git", ["-C", repoRoot, "worktree", "prune"]);
  fs.mkdirSync(path.dirname(LATEST), { recursive: true });
  await run("git", ["-C", repoRoot, "worktree", "add", "-q", "--detach", LATEST, "origin/main"]);
  log(`made the latest-main checkout in ${LATEST}`);
}

/** Moves the hub's main checkout to the newest origin/main. Its servers
 * pick the change up themselves (Vite HMR, uvicorn --reload). */
async function updateLatest() {
  await run("git", ["-C", LATEST, "fetch", "-q", "origin", "main"]);
  await run("git", ["-C", LATEST, "checkout", "-q", "-f", "--detach", "origin/main"]);
}

async function refreshWorktrees() {
  const { stdout } = await run("git", ["-C", repoRoot, "worktree", "list", "--porcelain"]);
  const list = parseWorktrees(stdout).filter((w) => !SKIP_PREFIXES.some((p) => w.path.startsWith(p)));
  mainPath = list[0]?.path ?? repoRoot;
  const names = uniqueNames(list.map((w) => nameFor(w.path, mainPath, LATEST)));
  slots = assignSlots(names, slots);
  fs.writeFileSync(slotsFile, JSON.stringify(slots, null, 2));
  worktrees = list.map((w, i) => ({ ...w, name: names[i], ports: portsFor(slots[names[i]], PORT_BASE) }));
}
const byName = (n) => worktrees.find((w) => w.name === n);

// ------------------------------------------------------------- processes

// name -> { status, error, procs: { api, vite }, startedAt }
const running = new Map();
const pidFile = path.join(STATE, "pids.json");
const allPids = () => {
  const pids = [];
  for (const r of running.values()) for (const p of Object.values(r.procs)) if (p?.pid) pids.push(p.pid);
  if (engine.proc?.pid) pids.push(engine.proc.pid);
  for (const m of modelEngines.values()) if (m.proc?.pid) pids.push(m.proc.pid);
  pids.push(...phone.pids(), ...firstStart.pids());
  return pids;
};
const savePids = () => fs.writeFileSync(pidFile, JSON.stringify(allPids()));

/** Groups an earlier hub left running (it was killed with -9): stop them,
 * but only if the process still looks like ours. */
function reapLeftovers() {
  for (const pid of readJson(pidFile, [])) {
    try {
      const cmd = fs.readFileSync(`/proc/${pid}/cmdline`, "utf8");
      const env = fs.readFileSync(`/proc/${pid}/environ`, "utf8");
      if (env.includes("KOTOBA_HUB=1") || cmd.includes(STATE)) {
        process.kill(-pid, "SIGTERM");
        log(`stopped leftover process group ${pid}`);
      }
    } catch { /* gone, or not ours */ }
  }
  fs.writeFileSync(pidFile, "[]");
}

function logPath(name, proc) {
  return path.join(STATE, name, `${proc}.log`);
}

/** Starts a command in its own process group, output appended to its log.
 * opts.stdin / stdout / stderr "pipe" give the caller that stream instead. */
function startProc(name, proc, cmd, args, opts) {
  fs.mkdirSync(path.join(STATE, name), { recursive: true });
  const out = fs.openSync(logPath(name, proc), "a");
  fs.writeSync(out, `\n===== ${new Date().toISOString()} ${cmd} ${args.join(" ")}\n`);
  const { stdin = "ignore", stdout = out, stderr = out, ...rest } = opts;
  const child = spawn(cmd, args, {
    ...rest,
    env: { ...process.env, ...opts.env, KOTOBA_HUB: "1" },
    stdio: [stdin, stdout, stderr],
    detached: true,
  });
  fs.closeSync(out);
  child.exited = new Promise((resolve) => child.on("exit", (code, sig) => resolve({ code, sig })));
  child.on("error", (e) => log(`${name}/${proc}: ${e.message}`));
  return child;
}

async function stopProc(child, ms = 8000) {
  if (!child || child.exitCode !== null || child.signalCode !== null) return;
  try { process.kill(-child.pid, "SIGTERM"); } catch { return; }
  const timer = new Promise((r) => setTimeout(() => r("timeout"), ms));
  if ((await Promise.race([child.exited, timer])) === "timeout") {
    try { process.kill(-child.pid, "SIGKILL"); } catch { /* gone */ }
    await child.exited;
  }
}

function portOpen(port, host = "127.0.0.1") {
  return new Promise((resolve) => {
    const s = net.connect(port, host);
    s.once("connect", () => { s.destroy(); resolve(true); });
    s.once("error", () => resolve(false));
  });
}

async function waitFor(check, ms, child) {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    if (await check()) return true;
    if (child && child.exitCode !== null) return false;
    await new Promise((r) => setTimeout(r, 400));
  }
  return false;
}

/** The PYTHONPATH folder for a checkout: links to its python packages, the
 * same layout the desktop app uses (apps/desktop/src/paths.js). */
function linkPythonSource(dir, wtPath, packages) {
  fs.rmSync(dir, { recursive: true, force: true });
  fs.mkdirSync(dir, { recursive: true });
  for (const [mod, rel] of Object.entries(packages)) {
    const target = path.join(wtPath, rel);
    if (fs.existsSync(target)) fs.symlinkSync(target, path.join(dir, mod));
  }
}

// ---- the shared engine

const engine = { proc: null, status: "stopped", error: null };

const KOKORO_PACKAGES = { common: "engines/common", engine_kokoro: "engines/kokoro" };

function startKokoro(name, py, port, extraPackages = null) {
  return startProc(name, "engine", PYTHON, ["-m", "common.run"], {
    cwd: path.join(STATE, name),
    env: {
      PYTHONUTF8: "1",
      PYTHONPATH: extraPackages ? `${py}${path.delimiter}${extraPackages}` : py,
      HF_HOME: path.join(MODELS, "hf"),
      ENGINE_MODULE: "engine_kokoro.engine",
      ENGINE_HOST: "127.0.0.1",
      ENGINE_PORT: String(port),
      ENGINE_DEVICE: "cpu",
    },
  });
}

/** Whether a branch changes the Kokoro engine: then it gets one of its own. */
async function changesEngine(wtPath) {
  try {
    const base = (await run("git", ["-C", wtPath, "merge-base", "HEAD", "origin/main"])).stdout.trim();
    const { stdout } = await run("git", ["-C", wtPath, "diff", "--name-only", base, "--", ...Object.values(KOKORO_PACKAGES)]);
    return stdout.split("\n").some((f) => f && !f.includes("/tests/"));
  } catch { return false; }
}

async function ensureEngine() {
  if (engine.status === "running" && (await portOpen(ENGINE_PORT))) return;
  if (engine.starting) return engine.starting;
  engine.starting = (async () => {
    if (await portOpen(ENGINE_PORT)) { engine.status = "running"; return; } // an earlier hub's, still up
    engine.status = "starting";
    engine.error = null;
    const py = path.join(STATE, "_engine", "py");
    linkPythonSource(py, LATEST, KOKORO_PACKAGES);
    engine.proc = startKokoro("_engine", py, ENGINE_PORT);
    savePids();
    const ok = await waitFor(() => portOpen(ENGINE_PORT), 90_000, engine.proc);
    engine.status = ok ? "running" : "failed";
    if (!ok) engine.error = `the engine didn't start: see ${logPath("_engine", "engine")}`;
  })().finally(() => { engine.starting = null; });
  return engine.starting;
}

// ---- the voice model engines

// Kitten TTS, Zonos 3 and VoxCPM2 (ADR 0038), shared like the Kokoro engine
// and run from main's checkout too. The hub does what the desktop app's
// src/voicemodels.js does: every few seconds it asks each running api which
// engines it wants (`GET /api/engines/processes`, the models something
// needs now), starts an engine for each model some worktree wants and stops
// the ones none wants any more. The first load downloads the model's weights
// into the shared models folder. The Python runtime the hub uses already has
// the packages these models need, so there is nothing to install first.
const modelEngines = new Map(); // id -> { proc, status, error, noStartUntil }
const MODEL_RESTART_MS = 30_000;
let reconciling = false;

function modelEngine(id) {
  if (!modelEngines.has(id)) modelEngines.set(id, { proc: null, status: "stopped", error: null, noStartUntil: 0 });
  return modelEngines.get(id);
}

async function startModelEngine(id) {
  const m = modelEngine(id);
  const port = MODEL_PORTS[id];
  m.status = "starting";
  if (await portOpen(port)) { m.status = "running"; return; } // an earlier hub's, still up
  m.error = null;
  const dir = path.join(STATE, `_engine-${id}`);
  // Every engine package, as the desktop app has them (apps/desktop/src/
  // paths.js): Kitten borrows Kokoro's espeak-ng shim.
  linkPythonSource(path.join(dir, "py"), LATEST, {
    common: "engines/common",
    engine_kokoro: "engines/kokoro",
    ...Object.fromEntries(Object.keys(VOICE_MODELS).map((m) => [`engine_${m}`, `engines/${m}`])),
  });
  log(`starting the ${id} engine on port ${port}`);
  m.proc = startProc(`_engine-${id}`, "engine", PYTHON, ["-m", "common.run"], {
    cwd: dir,
    env: {
      PYTHONUTF8: "1",
      PYTHONPATH: path.join(dir, "py"),
      HF_HOME: path.join(MODELS, "hf"),
      ENGINE_MODULE: VOICE_MODELS[id],
      ENGINE_HOST: "127.0.0.1",
      ENGINE_PORT: String(port),
      ENGINE_DEVICE: "cpu",
    },
  });
  savePids();
  const ok = await waitFor(() => portOpen(port), 180_000, m.proc);
  m.status = ok ? "running" : "failed";
  if (!ok) {
    m.error = `the ${id} engine didn't start: see ${logPath(`_engine-${id}`, "engine")}`;
    m.noStartUntil = Date.now() + MODEL_RESTART_MS;
    await stopProc(m.proc);
    m.proc = null;
    savePids();
  }
}

async function stopModelEngine(id) {
  const m = modelEngine(id);
  log(`stopping the ${id} engine (no worktree needs it now)`);
  await stopProc(m.proc);
  m.proc = null;
  m.status = "stopped";
  savePids();
}

async function reconcileModels() {
  if (reconciling || !PYTHON) return;
  reconciling = true;
  try {
    const apis = worktrees.filter((w) => running.get(w.name)?.status === "running");
    const ports = apis.flatMap((w) => [w.ports.api, ...(firstStart.has(w.name) ? [w.ports.firstStart] : [])]);
    const bodies = await Promise.all(ports.map(async (port) => {
      try {
        const r = await fetch(`http://127.0.0.1:${port}/api/engines/processes`, { signal: AbortSignal.timeout(3000) });
        return r.ok ? await r.json() : null;
      } catch { return null; }
    }));
    const wanted = wantedModels(bodies);
    for (const id of Object.keys(VOICE_MODELS)) {
      const m = modelEngine(id);
      if (m.proc && m.proc.exitCode !== null) {
        log(`the ${id} engine exited; starting it again later if it's still needed`);
        m.proc = null;
        m.status = "stopped";
        m.noStartUntil = Date.now() + MODEL_RESTART_MS;
        savePids();
      }
      const idle = m.status === "stopped" || m.status === "failed";
      // Not awaited: a slow start mustn't hold up the other models (nor
      // stopping one); `status` is "starting" meanwhile.
      if (wanted.has(id) && idle && Date.now() >= m.noStartUntil) void startModelEngine(id);
      else if (!wanted.has(id) && m.proc) await stopModelEngine(id);
    }
  } finally {
    reconciling = false;
  }
}

// ---- one worktree

const API_PACKAGES = { app: "apps/api/app", textpipe: "packages/textpipe/textpipe" };

function viteConfig(wt) {
  // Wraps the worktree's own vite.config.ts: the hub's port, HMR through the
  // hub's address, no /api proxy (the hub routes /api itself), and the
  // switcher script added to the page.
  const base = path.join(wt.path, "apps/web/vite.config.ts");
  return `// Generated by scripts/hub/hub.mjs for ${wt.path}
import base from ${JSON.stringify(base)};
const cfg = typeof base === "function" ? await base({ command: "serve", mode: "development" }) : base;
const { test, ...rest } = cfg;
export default {
  ...rest,
  root: ${JSON.stringify(path.join(wt.path, "apps/web"))},
  cacheDir: ${JSON.stringify(path.join(STATE, wt.name, "vite-cache"))},
  plugins: [...(cfg.plugins || []), {
    name: "kotoba-hub-switcher",
    transformIndexHtml: () => [
      { tag: "script", attrs: { src: "/__hub/first-start.js" }, injectTo: "head-prepend" },
      { tag: "link", attrs: { rel: "icon", href: "/__hub/favicon.svg" }, injectTo: "head" },
      { tag: "script", attrs: { src: "/__hub/bar.js", defer: true }, injectTo: "body" },
    ],
  }, {
    // A plain module the page has loaded (a store, the player runtime, the
    // API client) reloads the whole page instead of being hot-swapped: a
    // swapped store starts over empty, and an open book then sits on
    // "Opening…" for good. Components and CSS still update in place.
    name: "kotoba-hub-reload-modules",
    hotUpdate({ file, modules }) {
      if (this.environment.name !== "client" || !modules.length) return;
      if (!/\\.(ts|js|mjs)$/.test(file) || file.endsWith(".d.ts")) return;
      this.environment.hot.send({ type: "full-reload", path: "*" });
      return [];
    },
  }],
  server: {
    ...(cfg.server || {}),
    host: "127.0.0.1",
    port: ${wt.ports.vite},
    strictPort: true,
    allowedHosts: true,
    hmr: { protocol: "ws", clientPort: ${HUB_PORT} },
    proxy: {},
  },
};
`;
}

/** What a worktree's processes need installed, as one text to compare: the
 * names of its Python packages (the runtime decides their versions) and its
 * package-lock.json. */
function packagesOf(wt) {
  const read = (file) => { try { return fs.readFileSync(path.join(wt.path, file), "utf8"); } catch { return ""; } };
  const npm = createHash("sha1").update(read("apps/web/package-lock.json")).digest("hex");
  return [npm, ...packageNames(read("apps/desktop/runtime/requirements-cpu.txt"))].join(" ");
}

// Code reloads by itself in a running worktree, packages don't: they are
// installed at its start. So a commit that changes them (one that lands on
// dev) starts it again. Only once they were the same twice: git may be busy.
async function restartForPackages() {
  for (const [name, r] of [...running]) {
    const wt = byName(name);
    if (r.status !== "running" || !wt || wt.path === LATEST) continue;
    const now = packagesOf(wt);
    const settled = r.packagesSeen === now;
    r.packagesSeen = now;
    if (now === r.packages || !settled) continue;
    log(`${name}: its packages changed, starting it again`);
    const hadPhone = phone.statusOf(name) !== "stopped";
    await stopWorktree(name);
    await startWorktree(name);
    if (hadPhone) phone.start(name);
  }
}

/** A worktree's api on `port`, with `data` as its data folder. */
function startApi(wt, proc, port, data, enginePort) {
  const dir = path.join(STATE, wt.name);
  return startProc(wt.name, proc, PYTHON, [
    "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port),
    "--reload", "--reload-dir", path.join(wt.path, "apps/api/app"),
    "--reload-dir", path.join(wt.path, "packages/textpipe/textpipe"),
    "--timeout-graceful-shutdown", "1",
  ], {
    cwd: dir,
    env: {
      PYTHONUTF8: "1",
      PYTHONPATH: `${path.join(dir, "py")}${path.delimiter}${path.join(dir, "packages")}`,
      HF_HOME: path.join(MODELS, "hf"),
      DATA_DIR: data,
      MODELS_DIR: MODELS,
      STATIC_DIR: path.join(dir, "no-static"),
      KOTOBA_LOG_DIR: dir,
      HOST_HOME: HOME,
      ENGINE_URL_KOKORO: `http://127.0.0.1:${enginePort}`,
      NLTK_DATA: path.join(MODELS, "nltk_data"),
      HF_HUB_OFFLINE: "1",
      // Every voice model the hub can run (the desktop app's list on
      // Linux); the api leaves out what needs a GPU.
      KOTOBA_ENGINES: ["kokoro", ...Object.keys(VOICE_MODELS)].join(","),
      KOTOBA_DEVICE: "cpu",
      ...Object.fromEntries(Object.entries(MODEL_PORTS).map(([id, port]) => [`ENGINE_URL_${id.toUpperCase()}`, `http://127.0.0.1:${port}`])),
      // The phone's desktop side (phone-dev-server.js) talks to it as
      // the desktop app does, with Host: kotoba.
      KOTOBA_ALLOWED_HOSTS: "kotoba",
    },
  });
}

async function startWorktree(name) {
  const wt = byName(name);
  if (!wt) throw new Error(`no worktree ${name}`);
  const cur = running.get(name);
  if (cur && ["starting", "running"].includes(cur.status)) return;
  if (!PYTHON) throw new Error("no Kotoba Python runtime in ~/.local/share/kotoba/runtime: open the desktop app once first, or set KOTOBA_HUB_PYTHON");
  const r = { status: "starting", step: "", error: null, procs: {}, startedAt: Date.now(), packages: packagesOf(wt) };
  running.set(name, r);
  const dir = path.join(STATE, name);
  fs.mkdirSync(path.join(dir, "data"), { recursive: true });
  try {
    const web = path.join(wt.path, "apps/web");
    if (wt.path === LATEST) { r.step = "updating to the latest main"; await updateLatest(); }
    // npm ci when there are no packages yet, or package-lock.json changed
    // since the hub last installed them (latest main moves).
    const lockHashFile = path.join(STATE, name, "npm-lock");
    const lockHash = (() => { try { return createHash("sha1").update(fs.readFileSync(path.join(web, "package-lock.json"))).digest("hex"); } catch { return ""; } })();
    const hasModules = fs.existsSync(path.join(web, "node_modules/vite"));
    const known = fs.existsSync(lockHashFile) ? fs.readFileSync(lockHashFile, "utf8") : null;
    if (hasModules && known === null) fs.writeFileSync(lockHashFile, lockHash);
    if (!hasModules || (known !== null && known !== lockHash)) {
      r.step = hasModules ? "npm ci (its packages changed)" : "npm ci (first start of this worktree)";
      const npm = startProc(name, "setup", "npm", ["ci", "--no-audit", "--no-fund"], { cwd: web, env: {} });
      r.procs.setup = npm;
      const { code } = await npm.exited;
      delete r.procs.setup;
      if (r.status !== "starting") return; // stopped meanwhile
      if (code !== 0) throw new Error(`npm ci failed: see the setup log`);
      fs.writeFileSync(lockHashFile, lockHash);
    }
    // What this branch's api needs on top of the installed app's runtime.
    r.step = "python packages";
    const packages = path.join(dir, "packages");
    const extra = startProc(name, "setup", path.join(HERE, "api-packages.sh"), [wt.path, PYTHON, packages], { cwd: dir, env: {} });
    r.procs.setup = extra;
    const extraDone = await extra.exited;
    delete r.procs.setup;
    if (r.status !== "starting") return;
    if (extraDone.code !== 0) throw new Error("couldn't install this branch's python packages: see the setup log");
    r.step = "engine";
    let enginePort = ENGINE_PORT;
    if (wt.path !== LATEST && (await changesEngine(wt.path))) {
      enginePort = wt.ports.engine;
      if (await portOpen(enginePort)) throw new Error(`port ${enginePort} (engine) is already taken`);
      const enginePy = path.join(dir, "engine-py");
      linkPythonSource(enginePy, wt.path, KOKORO_PACKAGES);
      r.procs.engine = startKokoro(name, enginePy, enginePort, packages);
      savePids();
      if (!(await waitFor(() => portOpen(enginePort), 90_000, r.procs.engine))) {
        throw new Error("this branch's own engine didn't start: see the engine log");
      }
    } else {
      await ensureEngine();
      if (engine.status !== "running") throw new Error(engine.error || "the engine isn't running");
    }
    if (r.status !== "starting") return;

    r.step = "api and Vite";
    for (const [proc, port] of [["api", wt.ports.api], ["vite", wt.ports.vite]]) {
      if (await portOpen(port)) throw new Error(`port ${port} (${proc}) is already taken`);
    }
    linkPythonSource(path.join(dir, "py"), wt.path, API_PACKAGES);
    r.enginePort = enginePort;
    r.procs.api = startApi(wt, "api", wt.ports.api, path.join(dir, "data"), enginePort);
    const cfgFile = path.join(dir, "vite.config.mjs");
    fs.writeFileSync(cfgFile, viteConfig(wt));
    r.procs.vite = startProc(name, "vite", process.execPath, [
      path.join(web, "node_modules/vite/bin/vite.js"), "--config", cfgFile,
    ], { cwd: web, env: {} });
    savePids();
    const [apiOk, viteOk] = await Promise.all([
      waitFor(async () => {
        try { return (await fetch(`http://127.0.0.1:${wt.ports.api}/api/health`)).ok; } catch { return false; }
      }, 120_000, r.procs.api),
      waitFor(() => portOpen(wt.ports.vite), 60_000, r.procs.vite),
    ]);
    if (r.status !== "starting") return;
    if (!apiOk) throw new Error("the api didn't start: see the api log");
    if (!viteOk) throw new Error("Vite didn't start: see the vite log");
    r.step = "test books";
    await seedTestBook(wt).catch((e) => log(`${name}: no test books: ${e.message}`));
    r.status = "running";
    r.step = "";
    log(`${name} running: http://${name}.localhost:${HUB_PORT}`);
    for (const [proc, child] of Object.entries(r.procs)) {
      child.exited.then(({ code, sig }) => {
        if (running.get(name) === r && r.status === "running") {
          r.status = "failed";
          r.error = `${proc} exited (${sig || code}): see the ${proc} log`;
        }
      });
    }
  } catch (e) {
    r.status = "failed";
    r.error = e.message;
    await Promise.all(Object.values(r.procs).map((c) => stopProc(c)));
    r.procs = {};
    savePids();
  }
}

// ---- its phone app

/** Starts a worktree's app (if needed) and waits until it runs. */
async function ensureWorktree(name) {
  startWorktree(name);
  for (;;) {
    const r = running.get(name);
    if (r?.status === "running") return;
    if (!r || r.status === "failed") throw new Error(`its app didn't start: ${r?.error || "stopped"}`);
    await new Promise((res) => setTimeout(res, 500));
  }
}

const phone = createPhone({ STATE, log, startProc, stopProc, savePids, worktree: (n) => byName(n), ensureWorktree });

// ---- its first start

const firstStart = createFirstStart({
  STATE, log, startProc, stopProc, savePids, waitFor,
  startApi: (wt, data) => startApi(wt, "first-start-api", wt.ports.firstStart, data, running.get(wt.name)?.enginePort ?? ENGINE_PORT),
  copyBooks: (wt, dir) => copyTestBooks(wt, dir, TEST_BOOKS),
});

/** Everything on first-start.<name>.localhost, for a running worktree. */
async function firstStartRequest(req, res, url, wt) {
  const base = "/__hub/first-start";
  if (url.pathname === base) {
    // Another address is another origin, but it's the same one every time:
    // what the app keeps in the browser goes too.
    return send(res, 200, `<!doctype html><meta charset="utf-8"><title>First start</title><body style="background:#121417;color:#a8adb5;font:15px system-ui"><script>
localStorage.clear(); sessionStorage.clear();
fetch("${base}/begin" + (location.search === "?update" ? "/update" : ""), { method: "POST" }).then(async (r) => { if (r.ok) location.replace("/"); else document.body.textContent = (await r.json()).error; });
</script>`, "text/html; charset=utf-8");
  }
  if (url.pathname.startsWith(`${base}/`)) {
    const [what, arg] = url.pathname.slice(base.length + 1).split("/");
    if (req.method !== "POST") {
      if (!firstStart.has(wt.name)) return send(res, 404, { error: "not started" });
      if (what === "events") return firstStart.events(req, res, wt.name);
      if (what === "folders") return send(res, 200, firstStart.folders(wt.name));
      return send(res, 404, { error: "not found" });
    }
    if (!originAllowed(req.headers.origin, HUB_PORT)) return send(res, 403, { error: "origin" });
    try {
      if (what === "begin") await firstStart.begin(wt, arg === "update");
      else if (what === "reopen") await firstStart.reopen(wt);
      else if (what === "skip") firstStart.skip(wt.name);
      else if (what === "fail") firstStart.fail(wt.name, arg);
      else return send(res, 404, { error: "not found" });
      return send(res, 200, { ok: true });
    } catch (e) {
      return send(res, 400, { error: e.message });
    }
  }
  const api = url.pathname === "/api" || url.pathname.startsWith("/api/");
  if (!firstStart.has(wt.name)) {
    if (api) return send(res, 503, "not started", "text/plain");
    if (url.pathname === "/") { res.writeHead(302, { Location: base, "Cache-Control": "no-store" }); return res.end(); }
  }
  // As the desktop app until setup is done (apps/desktop/src/scheme.js).
  if (api && firstStart.inSetup(wt.name)) return send(res, 503, "Kotoba is still setting up", "text/plain");
  proxy(req, res, api ? wt.ports.firstStart : wt.ports.vite, { api });
}

/** /__hub/phone and below, on a worktree's address. */
async function phoneRequest(req, res, url, wt) {
  const sub = url.pathname.slice("/__hub/phone".length);
  if (sub === "" || sub === "/") return serveFile(res, "phone.html", "text/html; charset=utf-8");
  if (sub === "/state") return send(res, 200, { ...phone.state(wt.name), name: wt.name, app: running.get(wt.name)?.status ?? "stopped" });
  if (sub === "/screen") return phone.screen(req, res, url);
  if (sub === "/audio") return phone.audio(req, res);
  if (sub === "/log") {
    const proc = ["phone", "phone-build", "phone-desktop", "setup", "emulator"].includes(url.searchParams.get("proc")) ? url.searchParams.get("proc") : "phone";
    return send(res, 200, { log: await tail(phone.logFile(wt.name, proc)) });
  }
  if (req.method !== "POST") return send(res, 404, { error: "not found" });
  if (!originAllowed(req.headers.origin, HUB_PORT)) return send(res, 403, { error: "origin" });
  try {
    if (sub === "/input") { await phone.input(await readBody(req)); return send(res, 200, { ok: true }); }
    if (sub === "/start") { phone.start(wt.name); return send(res, 202, { ok: true }); }
    if (sub === "/stop") { await phone.stop(wt.name); return send(res, 200, { ok: true }); }
    if (sub === "/rebuild") { await phone.stop(wt.name); phone.start(wt.name); return send(res, 202, { ok: true }); }
    if (sub === "/reload") { await phone.reload(wt.name, false); return send(res, 200, { ok: true }); }
    if (sub === "/restart") { await phone.reload(wt.name, true); return send(res, 200, { ok: true }); }
    if (sub === "/reach") { phone.setReach(wt.name, !!(await readBody(req)).on); return send(res, 200, { ok: true }); }
    if (sub === "/emulator/stop") { await phone.stopEmulator(); return send(res, 200, { ok: true }); }
  } catch (e) {
    return send(res, 400, { error: e.message });
  }
  return send(res, 404, { error: "not found" });
}

// ---- the test books

// Every worktree starts with a few books in its library, so there is always
// something to try, each taking a different path through the app (all from
// samples/, public domain or CC; see samples/README.md):
// - a 50-page novel PDF with running headers and page numbers,
// - a two-column academic paper with citations, URLs and figures,
// - a scanned page with no text layer, read in by OCR,
// - an EPUB with a table of contents, pictures, a footnote and a table,
// - an EPUB whose front matter is plain text with no markup,
// - four short EPUBs for Language learning: the first chapters of a Spanish
//   and of a Japanese novel, and of the English translation of each. They
//   are paired, so the library has its Language learning collection.
// The first start makes <state>/<name>/library/ with the books in it, sets
// it as the library folder through the worktree's own api and has the api
// read it in. `seeded` (next to the data folder, so a data copy doesn't
// carry it) lists the books it was given: a book you removed isn't put back,
// and one added to this list later comes at the next start. "Reset to the
// test books" removes the file, so the next start gives them all again.
const TEST_BOOKS = [
  ["samples/book.pdf", "Dr Jekyll and Mr Hyde.pdf"],
  ["samples/paper.pdf", "Conversational Health Agent (two-column paper).pdf"],
  ["samples/scanned.pdf", "Scanned page (OCR).pdf"],
  ["samples/outline-images.epub", "The Annex Diaries (with pictures).epub"],
  ["samples/outline-plain.epub", "The Annex Diaries (plain front matter).epub"],
  ["samples/quijote-es.epub", "Don Quijote (Spanish).epub"],
  ["samples/quixote-en.epub", "Don Quixote (English).epub"],
  ["samples/botchan-ja.epub", "Botchan (Japanese).epub"],
  ["samples/botchan-en.epub", "Botchan (English).epub"],
];
// [the book, its translation], paired once both are read in.
const TEST_PAIRS = [
  ["Don Quijote (Spanish).epub", "Don Quixote (English).epub"],
  ["Botchan (Japanese).epub", "Botchan (English).epub"],
];
const seededFile = (name) => path.join(STATE, name, "seeded");

/** Puts samples in a folder, under the names they get there; returns those. */
function copyTestBooks(wt, lib, books) {
  const added = [];
  for (const [sample, as] of books) {
    // An older worktree may not have every sample: main's checkout has them.
    const src = [wt.path, LATEST].map((p) => path.join(p, sample)).find((f) => fs.existsSync(f));
    if (!src) { log(`${wt.name}: no ${sample}`); continue; }
    if (!fs.existsSync(path.join(lib, as))) fs.copyFileSync(src, path.join(lib, as));
    added.push(as);
  }
  return added;
}

async function seedTestBook(wt) {
  const file = seededFile(wt.name);
  const before = fs.existsSync(file) ? seededBooks(fs.readFileSync(file, "utf8")) : [];
  if (!before) return; // it has a library of its own
  const books = TEST_BOOKS.filter(([, as]) => !before.includes(as));
  if (!books.length) return;
  const api = `http://127.0.0.1:${wt.ports.api}/api`;
  const json = async (res) => { if (!res.ok) throw new Error(`${res.url}: ${res.status} ${await res.text()}`); return res.json(); };
  const settings = await json(await fetch(`${api}/settings`));
  const lib = path.join(STATE, wt.name, "library");
  if (before.length) {
    if (settings.library_folder_path !== lib) return; // another folder was chosen since
  } else {
    const docs = await json(await fetch(`${api}/docs`));
    if (settings.library_folder_path || (Array.isArray(docs) && docs.length)) {
      fs.writeFileSync(file, "already had a library\n");
      return;
    }
  }
  fs.mkdirSync(lib, { recursive: true });
  const added = copyTestBooks(wt, lib, books);
  if (!added.length) {
    if (before.length) return;
    throw new Error("none of the samples found");
  }
  if (!before.length) await json(await fetch(`${api}/settings`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ library_folder_path: lib }) }));
  await json(await fetch(`${api}/library/sync`, { method: "POST" }));
  fs.writeFileSync(file, seededText(lib, [...before, ...added]));
  log(`${wt.name}: added ${added.length} test books`);
  await pairTestBooks(api, json, added).catch((e) => log(`${wt.name}: test books not paired: ${e.message}`));
}

/** Makes the new pairs language learning books. A worktree from before
 * language learning keeps them as ordinary books. */
async function pairTestBooks(api, json, added) {
  const pairs = TEST_PAIRS.filter((pair) => pair.every((b) => added.includes(b)));
  if (!pairs.length) return;
  const until = Date.now() + 60_000;
  for (;;) {
    const docs = await json(await fetch(`${api}/docs`));
    const find = (book) => docs.find((d) => d.filename === book);
    const found = pairs.map((pair) => pair.map(find));
    if (found.flat().every((d) => d?.status === "ready")) {
      for (const [book, translation] of found) {
        const send = async (method, url, body) => json(await fetch(url, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }));
        await send("PUT", `${api}/docs/${book.id}/reference`, { reference_document_id: translation.id });
        await send("PATCH", `${api}/docs/${book.id}/settings`, { learning: true });
      }
      return;
    }
    if (Date.now() > until) throw new Error("they weren't read in within a minute");
    await new Promise((ok) => setTimeout(ok, 1000));
  }
}

async function stopWorktree(name) {
  await phone.stop(name); // its desktop side needs this api
  await firstStart.stop(name);
  const r = running.get(name);
  if (!r) return;
  r.status = "stopping";
  await Promise.all(Object.values(r.procs).map((c) => stopProc(c)));
  running.delete(name);
  savePids();
}

async function stopAll() {
  await phone.stopAll();
  await Promise.all([...running.keys()].map(stopWorktree));
  await stopProc(engine.proc);
  engine.status = "stopped";
  await Promise.all([...modelEngines.keys()].map(stopModelEngine));
  savePids();
}

// ------------------------------------------------------------- data

async function dataAction(name, action, from) {
  const r = running.get(name);
  if (r && r.status !== "failed") throw new Error("stop the worktree first");
  const data = path.join(STATE, name, "data");
  if (action === "reset") {
    await fsp.rm(data, { recursive: true, force: true });
    await fsp.mkdir(data, { recursive: true });
    await fsp.rm(seededFile(name), { force: true });
    await fsp.rm(path.join(STATE, name, "library"), { recursive: true, force: true });
    return;
  }
  // A copied library has its own books: no test books added on top.
  fs.writeFileSync(seededFile(name), `copied (${action})\n`);
  let src;
  if (action === "copy-real") src = REAL_DATA;
  else if (action === "copy-from" && byName(from)) src = path.join(STATE, from, "data");
  else throw new Error("unknown data action");
  if (!fs.existsSync(src)) throw new Error(`${src} doesn't exist`);
  await fsp.rm(data, { recursive: true, force: true });
  await fsp.mkdir(data, { recursive: true });
  // Everything but the database by reflink copy (cheap on btrfs), the
  // database through sqlite's backup, so a running desktop app's
  // half-written WAL doesn't give a broken copy.
  await run("bash", ["-c", 'shopt -s dotglob; for f in "$1"/*; do case "$(basename "$f")" in app.sqlite|app.sqlite-wal|app.sqlite-shm) ;; *) cp -a --reflink=auto "$f" "$2"/ ;; esac; done', "_", src, data]);
  if (fs.existsSync(path.join(src, "app.sqlite"))) {
    await run(PYTHON || "python3", ["-c",
      "import sqlite3,sys; s=sqlite3.connect(f'file:{sys.argv[1]}?mode=ro', uri=True); d=sqlite3.connect(sys.argv[2]); s.backup(d); d.close(); s.close()",
      path.join(src, "app.sqlite"), path.join(data, "app.sqlite")]);
  }
}

async function dataSize(name) {
  try {
    const { stdout } = await run("du", ["-sh", path.join(STATE, name, "data")]);
    return stdout.split("\t")[0];
  } catch { return null; }
}

// ------------------------------------------------------------- briefs

// What an agent says its worktree is and how to test it (`scripts/hub/hub
// up`), plus the maintainer's verdict on it, in <state>/<name>/brief.json.
const briefFile = (name) => path.join(STATE, name, "brief.json");
const readBrief = (name) => readJson(briefFile(name), null);

function writeBrief(name, input) {
  const prev = readBrief(name);
  const brief = { ...normalizeBrief(input), updatedAt: Date.now(), feedback: prev?.feedback ?? null, history: prev?.feedback ? [...(prev.history || []), prev.feedback].slice(-20) : prev?.history || [] };
  fs.mkdirSync(path.join(STATE, name), { recursive: true });
  fs.writeFileSync(briefFile(name), JSON.stringify(brief, null, 2));
  return brief;
}

function writeFeedback(name, input) {
  const brief = readBrief(name);
  if (!brief) throw new Error("this worktree has no brief to give a verdict on");
  if (input?.verdict === null) {
    // Withdrawn (given by mistake): back to the one before, if any.
    brief.feedback = brief.prevFeedback ?? null;
    delete brief.prevFeedback;
    fs.writeFileSync(briefFile(name), JSON.stringify(brief, null, 2));
    return brief.feedback;
  }
  if (!["good", "needs-work"].includes(input?.verdict)) throw new Error("verdict must be good or needs-work");
  const tried = Array.isArray(input.tried) ? input.tried.filter((i) => Number.isInteger(i) && i >= 0 && i < brief.test.length) : null;
  brief.prevFeedback = brief.feedback;
  brief.feedback = { verdict: input.verdict, note: String(input.note ?? "").trim().slice(0, 4000), tried, at: Date.now() };
  fs.writeFileSync(briefFile(name), JSON.stringify(brief, null, 2));
  return brief.feedback;
}

// ------------------------------------------------------------- git info

const git = async (wtPath, ...args) => (await run("git", ["-C", wtPath, ...args], { maxBuffer: 32 << 20 })).stdout;

/** What a worktree is compared with: `dev` when it branched off the local
 * dev integration branch (its fork point is a dev commit that isn't on
 * main yet), otherwise origin/main. dev itself, main and the main checkout
 * compare with main. Returns { ref, label }. */
async function baseFor(wt) {
  const main = { ref: "origin/main", label: "main" };
  if (wt.name === "main" || wt.name === "main-checkout" || wt.branch === "dev") return main;
  const fork = (await git(wt.path, "merge-base", "dev", "HEAD").catch(() => "")).trim();
  if (!fork) return main; // no local dev branch
  const onMain = await git(wt.path, "merge-base", "--is-ancestor", fork, "origin/main").then(() => true, () => false);
  return onMain ? main : { ref: "dev", label: "dev" };
}

async function gitSummary(wt) {
  const base = await baseFor(wt);
  const pinned = wt.path === LATEST || wt.branch === "dev";
  const [status, counts] = await Promise.all([
    git(wt.path, "status", "--porcelain").catch(() => ""),
    git(wt.path, "rev-list", "--left-right", "--count", `${base.ref}...HEAD`).catch(() => "0\t0"),
  ]);
  const [behind, ahead] = counts.trim().split(/\s+/).map(Number);
  const subject = await git(wt.path, "log", "-1", "--format=%s%x09%cr").catch(() => "");
  const [lastCommit, lastWhen] = subject.trim().split("\t");
  const landed = ahead > 0 && !pinned ? await landedFor(wt, base) : null;
  return { dirty: status.split("\n").filter(Boolean).length, ahead, behind, base: base.label, lastCommit, lastWhen, landed };
}

async function changes(wt) {
  const base = await baseFor(wt);
  const [commits, stat, status] = await Promise.all([
    git(wt.path, "log", "--format=%h%x09%s%x09%cr", `${base.ref}..HEAD`).catch(() => ""),
    git(wt.path, "diff", "--numstat", `${base.ref}...HEAD`).catch(() => ""),
    git(wt.path, "status", "--porcelain").catch(() => ""),
  ]);
  return {
    base: base.label,
    commits: commits.split("\n").filter(Boolean).map((l) => { const [hash, subject, when] = l.split("\t"); return { hash, subject, when }; }),
    files: stat.split("\n").filter(Boolean).map((l) => { const [add, del, file] = l.split("\t"); return { file, add, del }; }),
    uncommitted: status.split("\n").filter(Boolean).map((l) => ({ code: l.slice(0, 2), file: l.slice(3) })),
  };
}

/** The diff of one file, or with no file every committed change at once
 * (the hub page's files-changed view). */
async function fileDiff(wt, file, which) {
  if (which === "uncommitted") {
    const d = await git(wt.path, "diff", "HEAD", "--", file).catch(() => "");
    if (d) return d;
    // An untracked file: show it whole, as git would a new file.
    try {
      const lines = (await fsp.readFile(path.join(wt.path, file), "utf8")).replace(/\n$/, "").split("\n");
      return `diff --git a/${file} b/${file}\nnew file mode 100644\n--- /dev/null\n+++ b/${file}\n@@ -0,0 +1,${lines.length} @@\n` + lines.map((l) => "+" + l).join("\n");
    } catch { return ""; }
  }
  const range = `${(await baseFor(wt)).ref}...HEAD`;
  return git(wt.path, "diff", "--find-renames", range, ...(file ? ["--", file] : [])).catch((e) => e.message);
}

// PR per branch, from gh, cached.
const prCache = new Map();
async function prFor(branch) {
  if (!branch || branch === "main") return null;
  const hit = prCache.get(branch);
  if (hit && Date.now() - hit.at < 120_000) return hit.pr;
  prCache.set(branch, { at: Date.now(), pr: hit?.pr ?? null });
  try {
    const { stdout } = await run("gh", ["pr", "list", "--head", branch, "--state", "all", "--limit", "1", "--json", "number,title,url,state"], { cwd: repoRoot });
    const pr = JSON.parse(stdout)[0] ?? null;
    prCache.set(branch, { at: Date.now(), pr });
    return pr;
  } catch { return hit?.pr ?? null; }
}

// Agent sessions: the Claude Code transcript whose last cwd is in a worktree.
let sessionCache = { at: 0, map: new Map() };
async function sessions() {
  if (Date.now() - sessionCache.at < 15_000) return sessionCache.map;
  const map = new Map(); // wt path -> { title, modified }
  const wtPaths = worktrees.map((w) => w.path);
  const cutoff = Date.now() - 3 * 86400_000;
  for (const proj of fs.existsSync(TRANSCRIPTS) ? await fsp.readdir(TRANSCRIPTS) : []) {
    const dir = path.join(TRANSCRIPTS, proj);
    let files;
    try { files = (await fsp.readdir(dir)).filter((f) => f.endsWith(".jsonl")); } catch { continue; }
    for (const f of files) {
      const file = path.join(dir, f);
      let st;
      try { st = await fsp.stat(file); } catch { continue; }
      if (st.mtimeMs < cutoff) continue;
      const fh = await fsp.open(file, "r");
      try {
        const len = Math.min(st.size, 512 * 1024);
        const buf = Buffer.alloc(len);
        await fh.read(buf, 0, len, st.size - len);
        const info = sessionInfo(buf.toString("utf8"));
        const wt = info.cwd && worktreeForPath(info.cwd, wtPaths);
        if (!wt) continue;
        const prev = map.get(wt);
        if (!prev || prev.modified < st.mtimeMs) map.set(wt, { title: info.title, modified: st.mtimeMs, id: f.replace(/\.jsonl$/, "") });
      } finally { await fh.close(); }
    }
  }
  sessionCache = { at: Date.now(), map };
  return map;
}

async function worktreeList() {
  await refreshWorktrees();
  const sess = await sessions();
  const rows = await Promise.all(worktrees.map(async (wt) => {
    const r = running.get(wt.name);
    const [summary, pr] = await Promise.all([gitSummary(wt), prFor(wt.branch)]);
    return {
      name: wt.name,
      path: wt.path,
      branch: wt.branch,
      head: wt.head?.slice(0, 7),
      url: `http://${wt.name}.localhost:${HUB_PORT}/`,
      status: r?.status ?? "stopped",
      phone: phone.statusOf(wt.name),
      step: r?.step || null,
      error: r?.error ?? null,
      ports: wt.ports,
      issue: issueFromBranch(wt.branch),
      pr,
      session: sess.get(wt.path) ?? null,
      hasData: fs.existsSync(path.join(STATE, wt.name, "data", "app.sqlite")),
      brief: readBrief(wt.name),
      testState: testState(readBrief(wt.name)),
      ...summary,
    };
  }));
  for (const r of rows) r.move = whoseMove(r);
  return rows;
}

// ------------------------------------------------------------- landed?

// Whether a worktree's work is on dev or main already. dev-land.sh puts a
// branch on dev as one new commit and GitHub rewrites commits when it
// merges, so the commits themselves never are: compare what they change
// (git patch-id) and, failing that, the commit subject. The index covers
// dev's commits not on main, and main's last 400.
let landIndex = { key: null, ids: new Map(), subjects: new Map() };
async function landedIndex() {
  const key = (await git(repoRoot, "rev-parse", "origin/main", "dev").catch(() => git(repoRoot, "rev-parse", "origin/main").catch(() => ""))).trim();
  if (key === landIndex.key) return landIndex;
  const ids = new Map(), subjects = new Map();
  const hasDev = key.includes("\n");
  for (const [where, args] of [["main", ["-n", "400", "origin/main"]], ...(hasDev ? [["dev", ["origin/main..dev"]]] : [])]) {
    const meta = await git(repoRoot, "log", "--no-merges", "--format=%H%x09%h%x09%s%x09%cr", ...args).catch(() => "");
    const byHash = new Map();
    for (const l of meta.split("\n").filter(Boolean)) {
      const [full, hash, subject, when] = l.split("\t");
      const c = { where, hash, subject, when };
      byHash.set(full, c);
      subjects.set(bareSubject(subject), c);
    }
    const pids = await patchIds(["log", "-p", "--no-merges", ...args]);
    for (const [pid, full] of pids) if (byHash.has(full)) ids.set(pid, byHash.get(full));
  }
  landIndex = { key, ids, subjects };
  return landIndex;
}

/** `git <args> | git patch-id --stable` -> [[patchId, commit]]. */
async function patchIds(args, cwd = repoRoot) {
  const { stdout } = await run("bash", ["-c", 'git -C "$1" "${@:2}" | git -C "$1" patch-id --stable', "_", cwd, ...args], { maxBuffer: 256 << 20 }).catch(() => ({ stdout: "" }));
  return stdout.split("\n").filter(Boolean).map((l) => l.split(" "));
}

const landedCache = new Map(); // wt path -> { key, landed }
/** { where: "dev"|"main", hash, subject, when } for the commit its work
 * became, or null. Only asked for a worktree with commits of its own. */
async function landedFor(wt, base) {
  const idx = await landedIndex();
  const key = `${wt.head}|${idx.key}|${base.ref}`;
  const hit = landedCache.get(wt.path);
  if (hit?.key === key) return hit.landed;
  let landed = null;
  const fork = (await git(wt.path, "merge-base", base.ref, "HEAD").catch(() => "")).trim();
  if (fork) {
    const whole = await patchIds(["diff", fork, "HEAD"], wt.path);
    landed = idx.ids.get(whole[0]?.[0]) ?? null;
    if (!landed) {
      // Each commit on its own (an old PR merged commit by commit), then by subject.
      const each = await patchIds(["log", "-p", "--no-merges", `${fork}..HEAD`], wt.path);
      const found = each.map(([pid]) => idx.ids.get(pid));
      if (each.length && found.every(Boolean)) landed = found.find((c) => c.where === "dev") ?? found[0];
    }
    if (!landed) {
      const subjects = (await git(wt.path, "log", "--format=%s", `${fork}..HEAD`).catch(() => "")).split("\n").filter(Boolean);
      if (subjects.length === 1) landed = idx.subjects.get(bareSubject(subjects[0])) ?? null;
    }
  }
  landedCache.set(wt.path, { key, landed });
  return landed;
}

// ------------------------------------------------------------- dev -> main

let lastFetch = { at: 0, error: null };
async function fetchOrigin() {
  try {
    await run("git", ["-C", repoRoot, "fetch", "-q", "--prune", "origin", "main", "dev"]);
    lastFetch = { at: Date.now(), error: null };
    // "main" in the hub is the latest main: follow GitHub by itself.
    if (fs.existsSync(LATEST) && Number((await git(LATEST, "rev-list", "--count", "HEAD..origin/main")).trim()) > 0) {
      await updateLatest();
      log("main: moved to the newest origin/main");
    }
  } catch (e) {
    lastFetch = { at: lastFetch.at, error: String(e.stderr || e.message).trim().split("\n").pop() };
  }
}

let promotePrCache = { at: 0, pr: null };
/** The newest dev -> main PR, with its checks summed up. */
async function promotePr() {
  if (Date.now() - promotePrCache.at < 60_000) return promotePrCache.pr;
  promotePrCache.at = Date.now();
  try {
    const { stdout } = await run("gh", ["pr", "list", "--head", "dev", "--base", "main", "--state", "all", "--limit", "1",
      "--json", "number,title,url,state,createdAt,mergedAt,closedAt,autoMergeRequest,statusCheckRollup,mergeStateStatus"], { cwd: repoRoot });
    const pr = JSON.parse(stdout)[0] ?? null;
    if (pr) {
      const checks = pr.statusCheckRollup || [];
      const state = (c) => (c.status && c.status !== "COMPLETED" ? "pending" : ["SUCCESS", "NEUTRAL", "SKIPPED"].includes(c.conclusion ?? c.state) ? "pass" : c.state === "PENDING" ? "pending" : "fail");
      pr.checks = { pass: 0, fail: 0, pending: 0 };
      for (const c of checks) pr.checks[state(c)]++;
      pr.failing = checks.filter((c) => state(c) === "fail").map((c) => ({ name: c.name || c.context, url: c.detailsUrl || c.targetUrl }));
      pr.autoMerge = !!pr.autoMergeRequest;
      delete pr.statusCheckRollup; delete pr.autoMergeRequest;
    }
    promotePrCache.pr = pr;
  } catch { /* gh missing or offline: keep the last answer */ }
  return promotePrCache.pr;
}

const commitRows = (out) => out.split("\n").filter(Boolean).map((l) => {
  const [hash, subject, when, ts] = l.split("\t");
  return { hash, subject, when, at: Number(ts) * 1000, issues: issuesIn(subject) };
});

/** Everything the dev -> main strip on top of the hub page shows. */
async function pipeline() {
  const g = (...a) => git(repoRoot, ...a).then((s) => s.trim(), () => "");
  const fmt = "--format=%h%x09%s%x09%cr%x09%ct";
  const hasDev = !!(await g("rev-parse", "--verify", "-q", "dev"));
  const [mainHead, tag, latestHead, devCommits, devBehind, unpushed, pushedOnly, lastDevCommit, pr] = await Promise.all([
    g("log", "-1", fmt, "origin/main"),
    g("describe", "--tags", "--abbrev=0", "--match", "v*", "origin/main"),
    fs.existsSync(LATEST) ? git(LATEST, "rev-parse", "--short", "HEAD").then((s) => s.trim(), () => null) : null,
    hasDev ? g("log", "--no-merges", fmt, "origin/main..dev") : "",
    hasDev ? g("rev-list", "--count", "dev..origin/main") : "0",
    hasDev ? g("rev-list", "--count", "origin/dev..dev") : "0",
    hasDev ? g("rev-list", "--count", "dev..origin/dev") : "0",
    hasDev ? g("log", "-1", fmt, "dev") : "",
    promotePr(),
  ]);
  const [tagWhen, sinceTag, latestBehind] = await Promise.all([
    tag ? g("log", "-1", "--format=%cr", tag) : "",
    tag ? g("rev-list", "--count", `${tag}..origin/main`) : "",
    latestHead ? git(LATEST, "rev-list", "--count", "HEAD..origin/main").then((s) => Number(s.trim()), () => 0) : 0,
  ]);
  const devWt = worktrees.find((w) => w.branch === "dev");
  const commonDir = (await g("rev-parse", "--git-common-dir")) || ".git";
  return {
    fetched: lastFetch,
    main: {
      ...commitRows(mainHead)[0],
      release: tag ? { tag, when: tagWhen, since: Number(sinceTag) || 0 } : null,
      hub: latestHead ? { head: latestHead, behind: latestBehind } : null,
    },
    dev: hasDev ? {
      worktree: devWt?.name ?? null,
      commits: commitRows(devCommits),
      behind: Number(devBehind) || 0,
      unpushed: Number(unpushed) || 0,
      notLocal: Number(pushedOnly) || 0,
      last: commitRows(lastDevCommit)[0] ?? null,
      promoting: fs.existsSync(path.resolve(repoRoot, commonDir, "dev-promoted")),
    } : null,
    pr,
  };
}

// ------------------------------------------------------------- http

function send(res, code, body, type = "application/json") {
  const data = type === "application/json" ? JSON.stringify(body) : body;
  res.writeHead(code, { "Content-Type": type, "Cache-Control": "no-store" });
  res.end(data);
}

async function readBody(req) {
  const chunks = [];
  for await (const c of req) chunks.push(c);
  const s = Buffer.concat(chunks).toString("utf8");
  return s ? JSON.parse(s) : {};
}

async function tail(file, bytes = 64 * 1024) {
  try {
    const st = await fsp.stat(file);
    const fh = await fsp.open(file, "r");
    const len = Math.min(st.size, bytes);
    const buf = Buffer.alloc(len);
    await fh.read(buf, 0, len, st.size - len);
    await fh.close();
    return buf.toString("utf8");
  } catch { return ""; }
}

async function hubApi(req, res, url) {
  const parts = url.pathname.split("/").filter(Boolean); // ["api", "worktrees", name, action]
  if (req.method !== "GET" && !originAllowed(req.headers.origin, HUB_PORT)) return send(res, 403, { error: "origin" });
  if (parts[1] === "worktrees" && parts.length === 2) return send(res, 200, await worktreeList());
  if (parts[1] === "pipeline") {
    if (req.method === "POST") { await fetchOrigin(); promotePrCache.at = 0; }
    return send(res, 200, await pipeline());
  }
  if (parts[1] === "engine") {
    if (req.method === "POST") { await stopProc(engine.proc); engine.status = "stopped"; ensureEngine(); }
    return send(res, 200, { status: engine.status, error: engine.error, port: ENGINE_PORT, source: "latest main" });
  }
  if (parts[1] === "register" && req.method === "POST") {
    // `scripts/hub/hub up` / `note`: the worktree by its folder.
    const body = await readBody(req);
    await refreshWorktrees();
    const wtPath = worktreeForPath(path.resolve(String(body.path || "")), worktrees.map((w) => w.path));
    const wt = wtPath && worktrees.find((w) => w.path === wtPath);
    if (!wt) return send(res, 404, { error: `${body.path} isn't in a Kotoba worktree` });
    try {
      const brief = writeBrief(wt.name, body);
      if (body.start) startWorktree(wt.name);
      return send(res, 200, { name: wt.name, url: `http://${wt.name}.localhost:${HUB_PORT}/`, hub: `http://localhost:${HUB_PORT}/#${wt.name}`, brief });
    } catch (e) {
      return send(res, 400, { error: e.message });
    }
  }
  if (parts[1] !== "worktrees") return send(res, 404, { error: "not found" });
  await refreshWorktrees();
  const wt = byName(parts[2]);
  if (!wt) return send(res, 404, { error: "no such worktree" });
  const action = parts[3];
  try {
    if (req.method === "POST") {
      if (action === "start") { startWorktree(wt.name); return send(res, 202, { ok: true }); }
      if (action === "stop") { await stopWorktree(wt.name); return send(res, 200, { ok: true }); }
      if (action === "restart") { await stopWorktree(wt.name); startWorktree(wt.name); return send(res, 202, { ok: true }); }
      if (action === "feedback") return send(res, 200, writeFeedback(wt.name, await readBody(req)));
      if (action === "update") {
        if (wt.path !== LATEST) return send(res, 400, { error: "only main is updated by the hub" });
        await updateLatest();
        return send(res, 200, { ok: true });
      }
      if (action === "data") {
        const body = await readBody(req);
        await dataAction(wt.name, body.action, body.from);
        return send(res, 200, { ok: true });
      }
    }
    if (action === "changes") return send(res, 200, await changes(wt));
    if (action === "brief") {
      const r = running.get(wt.name);
      return send(res, 200, { name: wt.name, status: r?.status ?? "stopped", step: r?.step ?? null, error: r?.error ?? null, url: `http://${wt.name}.localhost:${HUB_PORT}/`, brief: readBrief(wt.name), testState: testState(readBrief(wt.name)) });
    }
    if (action === "diff") return send(res, 200, { diff: await fileDiff(wt, url.searchParams.get("file"), url.searchParams.get("which")) });
    if (action === "logs") {
      const proc = ["api", "vite", "setup", "first-start", "first-start-api"].includes(url.searchParams.get("proc")) ? url.searchParams.get("proc") : "api";
      return send(res, 200, { log: await tail(logPath(wt.name, proc)) });
    }
    if (action === "data") return send(res, 200, { size: await dataSize(wt.name), path: path.join(STATE, wt.name, "data") });
  } catch (e) {
    return send(res, 400, { error: e.message });
  }
  return send(res, 404, { error: "not found" });
}

function serveFile(res, file, type) {
  fs.readFile(path.join(HERE, file), (err, data) => (err ? send(res, 404, "missing", "text/plain") : send(res, 200, data, type)));
}

/** Pipes a request to 127.0.0.1:port. For the api the browser's Origin and
 * Sec-Fetch headers are dropped and Host set to 127.0.0.1, so its
 * same-origin guard (ADR 29) sees what it sees under the desktop app: a
 * request from the app itself. Only the hub can reach it this way. */
function proxy(req, res, port, { api }) {
  const headers = { ...req.headers, host: `127.0.0.1:${port}` };
  if (api) for (const h of ["origin", "referer", "sec-fetch-site", "sec-fetch-mode", "sec-fetch-dest"]) delete headers[h];
  const up = http.request({ host: "127.0.0.1", port, method: req.method, path: req.url, headers }, (ur) => {
    res.writeHead(ur.statusCode, ur.headers);
    ur.pipe(res);
  });
  up.on("error", (e) => { if (!res.headersSent) send(res, 502, `upstream: ${e.message}`, "text/plain"); else res.destroy(); });
  req.on("aborted", () => up.destroy());
  res.on("close", () => up.destroy());
  req.pipe(up);
}

/** A tab icon per worktree: its first letter on a colour from its name, so
 * tabs of different worktrees are told apart at a glance. */
function favicon(name) {
  let h = 0;
  for (const c of name) h = (h * 31 + c.charCodeAt(0)) % 360;
  const letter = name === "main" ? "M" : name[0].toUpperCase();
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="32" height="32" rx="7" fill="hsl(${h} 60% 42%)"/><text x="16" y="23" font-family="system-ui,sans-serif" font-size="20" font-weight="700" text-anchor="middle" fill="#fff">${letter}</text></svg>`;
}

function notRunningPage(name, status) {
  return `<!doctype html><meta charset="utf-8"><title>${name}</title>
<style>body{font:15px system-ui;background:#111;color:#ddd;display:grid;place-items:center;height:100vh;margin:0}
button{font:inherit;padding:.5em 1.2em;border-radius:6px;border:1px solid #555;background:#2a5;color:#fff;cursor:pointer}a{color:#8bf}</style>
<div><h2>${name}: ${status}</h2><p><button id=b>Start it</button> · <a href="http://localhost:${HUB_PORT}/">back to the hub</a></p><p id=s></p></div>
<script>
const s=document.getElementById("s");
document.getElementById("b").onclick=async()=>{await fetch("/__hub/start",{method:"POST"});poll()};
async function poll(){const r=await (await fetch("/__hub/me")).json();s.textContent=r.status+(r.step?": "+r.step:"")+(r.error?" — "+r.error:"");
 if(r.status==="running")location.reload();else if(r.status==="starting")setTimeout(poll,1000)}
${status === "starting" ? "poll()" : ""}
</script>`;
}

async function worktreeRequest(req, res, url, { name, firstStart: isFirstStart }) {
  const wt = byName(name) || (await refreshWorktrees(), byName(name));
  if (!wt) return send(res, 404, `no worktree called ${name}`, "text/plain");
  if (isFirstStart && running.get(name)?.status === "running" && (!url.pathname.startsWith("/__hub/") || /^\/__hub\/first-start(\/|$)/.test(url.pathname))) return firstStartRequest(req, res, url, wt);
  if (url.pathname === "/__hub/phone" || url.pathname.startsWith("/__hub/phone/")) return phoneRequest(req, res, url, wt);
  if (url.pathname.startsWith("/__hub/")) {
    // Each address its own bar: a first start's, or the worktree switcher.
    if (url.pathname === "/__hub/first-start.js") return isFirstStart ? serveFile(res, "first-start.js", "text/javascript") : send(res, 200, "", "text/javascript");
    if (url.pathname === "/__hub/bar.js" && isFirstStart) return send(res, 200, "", "text/javascript");
    if (url.pathname === "/__hub/bar.js") return serveFile(res, "bar.js", "text/javascript");
    if (url.pathname === "/__hub/hub.css") return serveFile(res, "hub.css", "text/css");
    if (url.pathname === "/__hub/favicon.svg") return send(res, 200, favicon(name), "image/svg+xml");
    if (url.pathname === "/__hub/worktrees") return send(res, 200, { me: name, hub: `http://localhost:${HUB_PORT}/`, list: await worktreeList() });
    if (url.pathname === "/__hub/me") { const r = running.get(name); return send(res, 200, { status: r?.status ?? "stopped", step: r?.step, error: r?.error }); }
    if (url.pathname === "/__hub/start" && req.method === "POST") {
      if (!originAllowed(req.headers.origin, HUB_PORT)) return send(res, 403, { error: "origin" });
      startWorktree(name);
      return send(res, 202, { ok: true });
    }
    return send(res, 404, "not found", "text/plain");
  }
  const r = running.get(name);
  if (!r || r.status !== "running") return send(res, 503, notRunningPage(name, r?.status ?? "stopped"), "text/html");
  proxy(req, res, url.pathname.startsWith("/api/") || url.pathname === "/api" ? wt.ports.api : wt.ports.vite, { api: url.pathname.startsWith("/api") });
}

async function handle(req, res) {
  const route = routeHost(req.headers.host, HUB_PORT);
  if (!route) return send(res, 421, "unknown host", "text/plain");
  const url = new URL(req.url, "http://x");
  try {
    if (route.kind === "worktree") return await worktreeRequest(req, res, url, route);
    if (url.pathname === "/") return serveFile(res, "ui.html", "text/html; charset=utf-8");
    if (url.pathname === "/hub.css") return serveFile(res, "hub.css", "text/css");
    if (url.pathname.startsWith("/api/")) return await hubApi(req, res, url);
    send(res, 404, "not found", "text/plain");
  } catch (e) {
    log(e.stack);
    if (!res.headersSent) send(res, 500, { error: e.message });
  }
}

/** Websocket upgrades: Vite's HMR on a worktree address. */
function upgrade(req, socket, head) {
  const route = routeHost(req.headers.host, HUB_PORT);
  const wt = route?.kind === "worktree" && byName(route.name);
  const r = wt && running.get(wt.name);
  if (!r || r.status !== "running") return socket.destroy();
  const port = req.url.startsWith("/api") ? wt.ports.api : wt.ports.vite;
  const up = net.connect(port, "127.0.0.1", () => {
    const headers = { ...req.headers, host: `127.0.0.1:${port}` };
    let raw = `${req.method} ${req.url} HTTP/1.1\r\n`;
    for (const [k, v] of Object.entries(headers)) for (const vv of [].concat(v)) raw += `${k}: ${vv}\r\n`;
    up.write(raw + "\r\n");
    if (head?.length) up.write(head);
    up.pipe(socket);
    socket.pipe(up);
  });
  const close = () => { up.destroy(); socket.destroy(); };
  up.on("error", close);
  socket.on("error", close);
}

// ------------------------------------------------------------- main

reapLeftovers();
await ensureLatestCheckout().catch((e) => log(`couldn't make the latest-main checkout: ${e.message}`));
await refreshWorktrees();
// Keeps "behind main" counts and the dev -> main strip current.
fetchOrigin();
setInterval(fetchOrigin, 120_000);
let restarting = false;
setInterval(() => {
  if (restarting) return;
  restarting = true;
  restartForPackages().catch((e) => log(`packages: ${e.message}`)).finally(() => { restarting = false; });
}, 3000).unref?.();
setInterval(() => reconcileModels().catch((e) => log(`voice models: ${e.message}`)), 3000).unref?.();
const servers = [];
for (const host of ["127.0.0.1", "::1"]) {
  const s = http.createServer(handle);
  s.on("upgrade", upgrade);
  await new Promise((resolve, reject) => {
    s.once("error", (e) => (host === "::1" ? resolve() : reject(e)));
    s.listen(HUB_PORT, host, resolve);
  }).catch((e) => {
    console.error(`hub: can't listen on ${host}:${HUB_PORT}: ${e.message}`);
    process.exit(1);
  });
  servers.push(s);
}
log(`worktree hub: http://localhost:${HUB_PORT}/  (${worktrees.length} worktrees, state in ${STATE})`);
if (!PYTHON) log("warning: no Kotoba Python runtime found; open the desktop app once, or set KOTOBA_HUB_PYTHON");

let quitting = false;
async function quit() {
  if (quitting) return;
  quitting = true;
  log("stopping everything...");
  for (const s of servers) s.close();
  await stopAll();
  process.exit(0);
}
process.on("SIGINT", quit);
process.on("SIGTERM", quit);
process.on("SIGHUP", quit);

if (process.argv.includes("--start")) {
  for (const n of process.argv.slice(process.argv.indexOf("--start") + 1)) startWorktree(n);
}
