// Picks the runtime flavor: "rocm" (torch built for ROCm, engine on the
// AMD GPU) or "cpu". The rocm torch wheel bundles the ROCm userspace, so
// all a host needs is the amdgpu kernel driver's /dev/kfd plus a
// /dev/dri/renderD* node this user can open, i.e. membership of the
// `render` (and on some distros `video`) group. detect() is pure, with the
// filesystem injected, so it stays testable under plain `node --test`.
"use strict";

const fs = require("node:fs");
const path = require("node:path");

// Returns { flavor: "rocm" | "cpu" | "rocm-no-access" }. "rocm-no-access"
// means there is an AMD GPU but this user can't open it: main.js shows the
// group fix with a "Use CPU instead" escape rather than silently running
// on the CPU. KOTOBA_FLAVOR=cpu|rocm overrides everything (debugging, or an
// APU whose iGPU the rocm wheel doesn't support); `preferCpu` is the
// remembered "Use CPU instead" choice.
function detect({ exists, canAccess, renderNodes, env = {}, preferCpu = false }) {
  if (env.KOTOBA_FLAVOR === "cpu" || env.KOTOBA_FLAVOR === "rocm") return { flavor: env.KOTOBA_FLAVOR };
  if (preferCpu) return { flavor: "cpu" };
  if (!exists("/dev/kfd")) return { flavor: "cpu" };
  if (canAccess("/dev/kfd") && renderNodes().some(canAccess)) return { flavor: "rocm" };
  return { flavor: "rocm-no-access" };
}

// Shown for "rocm-no-access".
function permissionHelp() {
  return {
    command: "sudo usermod -aG render,video $USER",
    detail:
      "This computer has an AMD GPU, but your user account isn't allowed to use it yet. Add yourself to " +
      "the render and video groups (the command below), then log out and back in. Or run Kotoba on the " +
      "CPU instead: it works the same, just slower.",
  };
}

// How many engine processes to start for `requested` parallel books. Only
// the GPU flavor runs more than one: on the CPU, extra processes just fight
// over the same cores.
function engineCount({ flavor, requested }) {
  if (flavor !== "rocm") return 1;
  const n = Number(requested);
  return Number.isInteger(n) ? Math.min(Math.max(n, 1), 4) : 1;
}

function nodeExists(p) {
  return fs.existsSync(p);
}

function nodeCanAccess(p) {
  try {
    fs.accessSync(p, fs.constants.R_OK | fs.constants.W_OK);
    return true;
  } catch {
    return false;
  }
}

function nodeRenderNodes() {
  try {
    return fs
      .readdirSync("/dev/dri")
      .filter((n) => n.startsWith("renderD"))
      .map((n) => path.join("/dev/dri", n));
  } catch {
    return [];
  }
}

function detectHost({ env = process.env, preferCpu = false } = {}) {
  return detect({ exists: nodeExists, canAccess: nodeCanAccess, renderNodes: nodeRenderNodes, env, preferCpu });
}

module.exports = { engineCount, detect, detectHost, permissionHelp };
