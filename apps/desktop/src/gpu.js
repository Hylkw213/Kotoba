// Picks the compose flavor (rocm|cpu) and, for rocm, the host's video/
// render group GIDs that compose.rocm.yml's group_add needs to open
// /dev/dri and /dev/kfd from inside the container. Mirrors
// scripts/detect-gpu.sh's logic (named group first, falling back to
// whoever owns the device node) but as pure, injected functions instead of
// shell, so this stays spawn-free and testable with node:test alone.
"use strict";

function detect({ exists, statGid, getentGid }) {
  if (!exists("/dev/kfd")) return { flavor: "cpu" };
  return {
    flavor: "rocm",
    videoGid: getentGid("video") ?? statGid("/dev/dri/card0") ?? undefined,
    renderGid: getentGid("render") ?? statGid("/dev/kfd") ?? undefined,
  };
}

// Real implementations of detect()'s three injected functions, for
// callers (main.js) that want to run this against the actual host. Kept
// here rather than inlined in main.js so the fallback-order logic above
// has exactly one home; this half of the file does use node:fs and
// node:child_process, but detect() itself never touches them directly.
function nodeExists(p) {
  return require("node:fs").existsSync(p);
}

function nodeStatGid(p) {
  try {
    return require("node:fs").statSync(p).gid;
  } catch {
    return null;
  }
}

function nodeGetentGid(group) {
  try {
    const out = require("node:child_process").execFileSync("getent", ["group", group], {
      encoding: "utf8",
    });
    const gid = Number(out.trim().split(":")[2]);
    return Number.isFinite(gid) ? gid : null;
  } catch {
    return null; // group doesn't exist, or getent isn't installed
  }
}

function detectHost() {
  return detect({ exists: nodeExists, statGid: nodeStatGid, getentGid: nodeGetentGid });
}

module.exports = { detect, detectHost, nodeExists, nodeStatGid, nodeGetentGid };
