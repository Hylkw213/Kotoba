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
function resolvePaths({ env, homeDir, resourcesDir, dev = false, repoDir }) {
  const base = env.XDG_DATA_HOME ? path.join(env.XDG_DATA_HOME, "kotoba") : path.join(homeDir, ".local", "share", "kotoba");
  const dataDir = path.join(base, "data");
  const modelsDir = path.join(base, "models");
  const runtimeDir = path.join(base, "runtime");
  fs.mkdirSync(dataDir, { recursive: true });
  fs.mkdirSync(modelsDir, { recursive: true });
  const common = {
    dataDir,
    modelsDir,
    runtimeDir,
    logDir: path.join(base, "logs"),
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

module.exports = { resolvePaths, linkDevSource, firstNotOwned, PYTHON_PACKAGES };
