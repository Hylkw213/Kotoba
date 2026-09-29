// Per-user data location and bundled compose file paths. Deliberately
// outside both the repo and the packaged app's install dir (an AppImage
// mount, a squashed asar, ...) so a book library and downloaded models
// survive an app upgrade or reinstall.
"use strict";

const path = require("node:path");
const fs = require("node:fs");

// base dir: $XDG_DATA_HOME/kotoba if set, else ~/.local/share/kotoba (the
// XDG base-dir spec's own default) -- same convention as every other
// well-behaved Linux app, so no bespoke env var to document.
function resolvePaths({ env, homeDir, resourcesDir }) {
  const base = env.XDG_DATA_HOME
    ? path.join(env.XDG_DATA_HOME, "kotoba")
    : path.join(homeDir, ".local", "share", "kotoba");
  const dataDir = path.join(base, "data");
  const modelsDir = path.join(base, "models");
  fs.mkdirSync(dataDir, { recursive: true });
  fs.mkdirSync(modelsDir, { recursive: true });
  return {
    dataDir,
    modelsDir,
    composeFile: path.join(resourcesDir, "compose.yml"),
    rocmOverlay: path.join(resourcesDir, "compose.rocm.yml"),
  };
}

module.exports = { resolvePaths };
