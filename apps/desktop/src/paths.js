// Where everything lives. Per-user state is deliberately outside both the
// repo and the packaged app's install dir (an AppImage mount, a squashed
// asar, ...) so a book library, downloaded models and the Python runtime
// survive an app upgrade or reinstall.
//
// Kotoba's Python source is laid out the same way in both modes, as one
// PYTHONPATH entry holding the four top-level packages the processes
// import: app (apps/api/app), textpipe (packages/textpipe/textpipe),
// common (engines/common) and engine_kokoro (engines/kokoro). Packaged,
// scripts/release-app.sh copies them into resources/python; in dev,
// linkDevSource() symlinks them into the checkout so edits apply on the
// next start.
"use strict";

const path = require("node:path");
const fs = require("node:fs");

// Source dir in the checkout for each top-level package, relative to the
// repo root. scripts/release-app.sh copies the same four.
const PYTHON_PACKAGES = {
  app: "apps/api/app",
  textpipe: "packages/textpipe/textpipe",
  common: "engines/common",
  engine_kokoro: "engines/kokoro",
};

// base dir: $XDG_DATA_HOME/kotoba if set, else ~/.local/share/kotoba (the
// XDG base-dir spec's own default) -- same convention as every other
// well-behaved Linux app, so no bespoke env var to document.
//
// `resourcesDir` is the packaged app's resources dir
// (${process.resourcesPath}/resources, see electron-builder.yml's
// extraResources); in dev it's ignored in favour of `repoDir`.
// Linux's sockaddr_un.sun_path holds 108 bytes including the trailing NUL.
const MAX_SOCKET_PATH_BYTES = 107;
// Parallel prepare starts up to MAX_PARALLEL engine processes, each on its
// own socket (engine.sock, engine-2.sock, ...).
const MAX_PARALLEL = 4;
const ENGINE_SOCKET_NAMES = Array.from({ length: MAX_PARALLEL }, (_, i) => (i === 0 ? "engine.sock" : `engine-${i + 1}.sock`));
const SOCKET_NAMES = ["api.sock", ...ENGINE_SOCKET_NAMES];

// Directory for the api's and engine's unix sockets (ADR 0030), created
// 0700 so the kernel keeps every other user out. $XDG_RUNTIME_DIR/kotoba
// if set (tmpfs, cleaned at logout), else <base>/run. If either socket
// path would exceed the 108-byte limit (a long home dir), fall back to
// /tmp/kotoba-<uid>, which is only trusted if it's a real directory owned
// by us (not a symlink or another user's pre-created dir).
function ensureSocketDir({ env, base, uid = process.getuid(), tmpDir = "/tmp" }) {
  const fits = (dir) => SOCKET_NAMES.every((n) => Buffer.byteLength(path.join(dir, n)) <= MAX_SOCKET_PATH_BYTES);
  const make = (dir) => {
    fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
    fs.chmodSync(dir, 0o700);
    return dir;
  };
  const preferred = env.XDG_RUNTIME_DIR ? path.join(env.XDG_RUNTIME_DIR, "kotoba") : path.join(base, "run");
  if (fits(preferred)) return make(preferred);
  const fallback = path.join(tmpDir, `kotoba-${uid}`);
  fs.mkdirSync(fallback, { recursive: true, mode: 0o700 });
  const st = fs.lstatSync(fallback);
  if (!st.isDirectory() || st.uid !== uid) {
    throw new Error(`${fallback} exists but is not a directory owned by you; remove it and retry`);
  }
  fs.chmodSync(fallback, 0o700);
  return fallback;
}

// The api mirrors settings it needs before it runs to <dataDir>/launch.json
// (apps/api/app/services/launch_settings.py). Returns the requested number
// of parallel books, 1 when the file is missing or unreadable.
function readParallelPrepare(dataDir) {
  try {
    const n = Number(JSON.parse(fs.readFileSync(path.join(dataDir, "launch.json"), "utf8")).parallel_prepare);
    return Number.isInteger(n) ? Math.min(Math.max(n, 1), MAX_PARALLEL) : 1;
  } catch {
    return 1;
  }
}

function baseDir({ env, homeDir }) {
  return env.XDG_DATA_HOME ? path.join(env.XDG_DATA_HOME, "kotoba") : path.join(homeDir, ".local", "share", "kotoba");
}

// Disposable per-user cache (decoded-cover files): $XDG_CACHE_HOME/kotoba/covers
// if set, else the XDG default cache dir under home.
function coverCacheDir({ env, homeDir }) {
  return path.join(env.XDG_CACHE_HOME || path.join(homeDir, ".cache"), "kotoba", "covers");
}

function logDir({ env, homeDir }) {
  return path.join(baseDir({ env, homeDir }), "logs");
}

function resolvePaths({ env, homeDir, resourcesDir, dev = false, repoDir, uid, tmpDir }) {
  const base = baseDir({ env, homeDir });
  const dataDir = path.join(base, "data");
  const modelsDir = path.join(base, "models");
  const runtimeDir = path.join(base, "runtime");
  fs.mkdirSync(dataDir, { recursive: true });
  fs.mkdirSync(modelsDir, { recursive: true });
  const socketDir = ensureSocketDir({ env, base, uid, tmpDir });
  const common = {
    socketDir,
    apiSock: path.join(socketDir, "api.sock"),
    engineSock: path.join(socketDir, "engine.sock"),
    // Every possible engine socket (for cleanup); the first N are used.
    engineSocks: ENGINE_SOCKET_NAMES.map((n) => path.join(socketDir, n)),
    dataDir,
    modelsDir,
    runtimeDir,
    logDir: logDir({ env, homeDir }),
    pidFile: path.join(runtimeDir, "pids.json"),
  };
  if (dev) {
    return {
      ...common,
      pythonPath: path.join(runtimeDir, "dev-src"),
      staticDir: path.join(repoDir, "apps", "web", "dist"),
      lockDir: path.join(repoDir, "apps", "desktop", "runtime"),
      uv: null, // dev uses whatever `uv` is on PATH (main.js)
    };
  }
  return {
    ...common,
    pythonPath: path.join(resourcesDir, "python"),
    staticDir: path.join(resourcesDir, "python", "static"),
    lockDir: path.join(resourcesDir, "runtime"),
    uv: path.join(resourcesDir, "bin", "uv"),
  };
}

// Dev mode only: (re)create `pythonPath` as a dir of symlinks into the
// checkout, one per PYTHON_PACKAGES entry.
function linkDevSource(pythonPath, repoDir) {
  fs.rmSync(pythonPath, { recursive: true, force: true });
  fs.mkdirSync(pythonPath, { recursive: true });
  for (const [name, rel] of Object.entries(PYTHON_PACKAGES)) {
    fs.symlinkSync(path.join(repoDir, rel), path.join(pythonPath, name));
  }
}

// First file or dir under `dirs` not owned by `uid`, or null. The Docker
// version's containers ran as root, so upgrading from it leaves a
// root-owned data/models tree the native processes can't write to; the
// app checks this up front instead of failing halfway (a database write,
// a model download). Doesn't follow symlinks.
function firstNotOwned(dirs, uid) {
  const stack = [...dirs];
  while (stack.length) {
    const p = stack.pop();
    let st;
    try {
      st = fs.lstatSync(p);
    } catch {
      continue; // vanished, or not there yet
    }
    if (st.uid !== uid) return p;
    if (st.isDirectory()) {
      for (const name of fs.readdirSync(p)) stack.push(path.join(p, name));
    }
  }
  return null;
}

module.exports = { MAX_PARALLEL, ENGINE_SOCKET_NAMES, readParallelPrepare, baseDir, logDir, coverCacheDir, ensureSocketDir, MAX_SOCKET_PATH_BYTES, resolvePaths, linkDevSource, firstNotOwned, PYTHON_PACKAGES };
