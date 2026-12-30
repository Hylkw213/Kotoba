// Where everything lives. Per-user state is deliberately outside both the
// repo and the packaged app's install dir (an AppImage mount, a squashed
// asar, ...) so a book library, downloaded models and the Python runtime
// survive an app upgrade or reinstall.
//
// Kotoba's Python source is laid out the same way in both modes, as one
// PYTHONPATH entry holding the top-level packages the processes import:
// app (apps/api/app), textpipe (packages/textpipe/textpipe), common
// (engines/common) and one engine_<id> per engine (engines/<id>). Packaged,
// scripts/release-app.sh copies them into resources/python; in dev,
// linkDevSource() symlinks them into the checkout so edits apply on the
// next start.
"use strict";

const path = require("node:path");
const fs = require("node:fs");
const { ENGINES, MAX_PER_ENGINE, engineName } = require("./enginelist");

// Source dir in the checkout for each top-level package, relative to the
// repo root. scripts/release-app.sh copies the same ones.
const PYTHON_PACKAGES = {
  app: "apps/api/app",
  textpipe: "packages/textpipe/textpipe",
  common: "engines/common",
  engine_kokoro: "engines/kokoro",
  engine_kitten: "engines/kitten",
  engine_zonos: "engines/zonos",
  engine_voxcpm: "engines/voxcpm",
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
// One socket per engine process there can be (src/enginelist.js: engine.sock,
// engine-2.sock, ... engine-kitten.sock, engine-kitten-2.sock, ...). All of
// them count for the path-length check.
const engineSocketNames = (engineId) => Array.from({ length: MAX_PER_ENGINE }, (_, i) => `${engineName(engineId, i + 1)}.sock`);
const SOCKET_NAMES = ["api.sock", "agent.sock", ...Object.keys(ENGINES).flatMap(engineSocketNames)];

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

// Windows (ADR 0037): %LOCALAPPDATA%\Kotoba, the per-user, non-roaming
// place a multi-GB runtime and models belong (not %APPDATA%, which roams).
function baseDir({ env, homeDir, platform = process.platform }) {
  if (platform === "win32") return path.join(env.LOCALAPPDATA || path.join(homeDir, "AppData", "Local"), "Kotoba");
  return env.XDG_DATA_HOME ? path.join(env.XDG_DATA_HOME, "kotoba") : path.join(homeDir, ".local", "share", "kotoba");
}

// Disposable per-user cache (decoded-cover files): $XDG_CACHE_HOME/kotoba/covers
// if set, else the XDG default cache dir under home. Windows: under baseDir.
function coverCacheDir({ env, homeDir, platform = process.platform }) {
  if (platform === "win32") return path.join(baseDir({ env, homeDir, platform }), "cache", "covers");
  return path.join(env.XDG_CACHE_HOME || path.join(homeDir, ".cache"), "kotoba", "covers");
}

function logDir({ env, homeDir, platform = process.platform }) {
  return path.join(baseDir({ env, homeDir, platform }), "logs");
}

// On Windows there are no sockets (the api and engine get loopback ports,
// picked by main.js at launch, ADR 0037): apiSock is null, engineSocks empty and
// socketDir is just a private dir for the overlay file.
/** @param {{ env: NodeJS.ProcessEnv, homeDir: string, resourcesDir: string, dev?: boolean, repoDir: string, uid?: number, tmpDir?: string, platform?: NodeJS.Platform }} where */
function resolvePaths({ env, homeDir, resourcesDir, dev = false, repoDir, uid, tmpDir, platform = process.platform }) {
  const win = platform === "win32";
  const base = baseDir({ env, homeDir, platform });
  const dataDir = path.join(base, "data");
  const modelsDir = path.join(base, "models");
  const runtimeDir = path.join(base, "runtime");
  fs.mkdirSync(dataDir, { recursive: true });
  fs.mkdirSync(modelsDir, { recursive: true });
  let socketDir;
  if (win) {
    socketDir = path.join(base, "run");
    fs.mkdirSync(socketDir, { recursive: true });
  } else {
    socketDir = ensureSocketDir({ env, base, uid, tmpDir });
  }
  const common = {
    socketDir,
    apiSock: win ? null : path.join(socketDir, "api.sock"),
    // The `kotoba` command's (src/agent, ADR 55).
    agentSock: win ? null : path.join(socketDir, "agent.sock"),
    // Every possible socket of each engine, by engine id (its first process
    // first): what engines.js starts processes on, and what a new start
    // cleans up. None on Windows, where only Kokoro runs so far.
    engineSocks: win
      ? {}
      : Object.fromEntries(Object.keys(ENGINES).map((id) => [id, engineSocketNames(id).map((n) => path.join(socketDir, n))])),
    dataDir,
    modelsDir,
    runtimeDir,
    logDir: logDir({ env, homeDir, platform }),
    pidFile: path.join(runtimeDir, "pids.json"),
  };
  if (dev) {
    return {
      ...common,
      pythonPath: path.join(runtimeDir, "dev-src"),
      staticDir: path.join(repoDir, "apps", "web", "dist"),
      lockDir: path.join(repoDir, "apps", "desktop", "runtime"),
      agentDir: path.join(repoDir, "apps", "desktop", "agent"),
      uv: null, // dev uses whatever `uv` is on PATH (main.js)
    };
  }
  return {
    ...common,
    pythonPath: path.join(resourcesDir, "python"),
    staticDir: path.join(resourcesDir, "python", "static"),
    lockDir: path.join(resourcesDir, "runtime"),
    agentDir: path.join(resourcesDir, "agent"),
    uv: path.join(resourcesDir, "bin", win ? "uv.exe" : "uv"),
  };
}

// Parent dir of the phone service's files (src/phone/: its private key and
// the paired phones' secrets, in <it>/phone). Electron's userData on Linux;
// on Windows that is %APPDATA%, which roams -- domain machines copy it to a
// server -- so there it's baseDir (%LOCALAPPDATA%\Kotoba) instead, and a
// phone dir left in userData by an earlier version is moved over once.
function phoneParentDir({ userDataDir, env, homeDir, platform = process.platform, fsImpl = fs }) {
  if (platform !== "win32") return userDataDir;
  const parent = baseDir({ env, homeDir, platform });
  const from = path.join(userDataDir, "phone");
  const to = path.join(parent, "phone");
  if (fsImpl.existsSync(from) && !fsImpl.existsSync(to)) {
    fsImpl.mkdirSync(parent, { recursive: true });
    try {
      fsImpl.renameSync(from, to);
    } catch {
      // Another volume (a redirected profile): copy, then remove.
      fsImpl.cpSync(from, to, { recursive: true });
      fsImpl.rmSync(from, { recursive: true, force: true });
    }
  }
  return parent;
}

// Dev mode only: (re)create `pythonPath` as a dir of symlinks into the
// checkout, one per PYTHON_PACKAGES entry. Windows gets directory
// junctions, which (unlike symlinks) need neither admin rights nor
// Developer Mode.
function linkDevSource(pythonPath, repoDir, platform = process.platform) {
  fs.rmSync(pythonPath, { recursive: true, force: true });
  fs.mkdirSync(pythonPath, { recursive: true });
  for (const [name, rel] of Object.entries(PYTHON_PACKAGES)) {
    fs.symlinkSync(path.join(repoDir, rel), path.join(pythonPath, name), platform === "win32" ? "junction" : undefined);
  }
}

// First file or dir under `dirs` not owned by `uid`, or null. The Docker
// version's containers ran as root, so upgrading from it leaves a
// root-owned data/models tree the native processes can't write to; the
// app checks this up front instead of failing halfway (a database write,
// a model download). Doesn't follow symlinks. `deep: false` looks no further
// than what is right in `dirs`.
function firstNotOwned(dirs, uid, { deep = true } = {}) {
  const stack = [...dirs];
  while (stack.length) {
    const p = /** @type {string} */ (stack.pop());
    let st;
    try {
      st = fs.lstatSync(p);
    } catch {
      continue; // vanished, or not there yet
    }
    if (st.uid !== uid) return p;
    if (st.isDirectory() && (deep || dirs.includes(p))) {
      try {
        for (const name of fs.readdirSync(p)) stack.push(path.join(p, name));
      } catch {
        // ours, but closed to us: firstNotWritable says so
      }
    }
  }
  return null;
}

// The first of `dirs` (or a file right in one of them, such as the
// database) that Kotoba can't write to, as { path, code }, or null (#244).
// Owned by us isn't enough: a read-only mount (or a disk the kernel
// remounted read-only after an error) or a mode without write leaves the
// api starting as if all were well, then failing every write. Tries a real
// write in each folder (removed again); missing folders are skipped.
const NOT_WRITABLE_CODES = new Set(["EROFS", "EACCES", "EPERM"]);

function firstNotWritable(dirs, fsImpl = fs) {
  for (const dir of dirs) {
    let entries;
    try {
      if (!fsImpl.statSync(dir).isDirectory()) continue;
      entries = fsImpl.readdirSync(dir, { withFileTypes: true });
    } catch (err) {
      if (NOT_WRITABLE_CODES.has(err.code)) return { path: dir, code: err.code };
      continue; // not there yet: created later, by something that says so
    }
    const probe = path.join(dir, `.kotoba-write-test-${process.pid}`);
    try {
      fsImpl.writeFileSync(probe, "");
      fsImpl.unlinkSync(probe);
    } catch (err) {
      if (NOT_WRITABLE_CODES.has(err.code)) return { path: dir, code: err.code };
    }
    for (const entry of entries) {
      if (!entry.isFile()) continue;
      const file = path.join(dir, entry.name);
      try {
        fsImpl.accessSync(file, fs.constants.W_OK);
      } catch (err) {
        if (NOT_WRITABLE_CODES.has(err.code)) return { path: file, code: err.code };
      }
    }
  }
  return null;
}

// What the start-error screen says when Kotoba can't write to its folders,
// or null when it can (#244): { text, advice, details, command?, buttons }
// for fail() in main.js. `uid` null (Windows) skips the owner check; `deep`:
// see firstNotOwned.
function folderProblem(dirs, { uid = null, user = "", fsImpl = fs, deep = true } = {}) {
  const buttons = [{ id: "retry", label: "Check again" }];
  const notOwned = uid === null ? null : firstNotOwned(dirs, uid, { deep });
  if (notOwned) {
    return {
      text: "Kotoba can't write to its own files",
      advice: `${notOwned} belongs to another user. The Docker version of Kotoba ran as root and left files like this behind; the app now runs as you, so it needs them back.`,
      details: `Owned by another user: ${notOwned}`,
      command: `sudo chown -R ${user}: ${path.dirname(dirs[0])}`,
      buttons,
    };
  }
  const found = firstNotWritable(dirs, fsImpl);
  return found && notWritableProblem(found);
}

// The same screen for what resolvePaths threw when it couldn't make those
// folders (a first start); null when it is something else.
function cantMakeProblem(err) {
  if (!err || !err.path) return null;
  if (NOT_WRITABLE_CODES.has(err.code)) return notWritableProblem({ path: err.path, code: err.code });
  if (err.code !== "ENOTDIR" && err.code !== "EEXIST") return null;
  return {
    text: "Kotoba can't make its data folder",
    advice: `Something that isn't a folder is in the way of ${err.path}. Move or rename it, then press Check again.`,
    details: `Path: ${err.path}\nError: ${err.code}`,
    buttons: [{ id: "retry", label: "Check again" }],
  };
}

function notWritableProblem(found) {
  const advice =
    found.code === "EROFS"
      ? "The disk it is on is read-only. Check the disk: Linux makes a disk read-only after an error on it."
      : "Check the folder's owner and permissions.";
  return {
    text: "Kotoba can't write to its data folder",
    advice: `${found.path} can't be written to. ${advice} Then press Check again.`,
    details: `Path: ${found.path}\nError: ${found.code}`,
    buttons: [{ id: "retry", label: "Check again" }],
  };
}

module.exports = { baseDir, phoneParentDir, logDir, coverCacheDir, ensureSocketDir, MAX_SOCKET_PATH_BYTES, resolvePaths, linkDevSource, firstNotOwned, firstNotWritable, folderProblem, cantMakeProblem, PYTHON_PACKAGES };
