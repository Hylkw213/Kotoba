// Picks the runtime flavor: "rocm" (torch built for ROCm, engine on the
// AMD GPU), "cuda" (torch built for CUDA, engine on an NVIDIA GPU;
// UNTESTED on real hardware, see the README) or "cpu". The rocm torch wheel bundles the ROCm userspace, so
// all a host needs is the amdgpu kernel driver's /dev/kfd plus a
// /dev/dri/renderD* node this user can open, i.e. membership of the
// `render` (and on some distros `video`) group. The cuda wheel bundles the
// CUDA userspace too; it needs the proprietary NVIDIA kernel driver, which
// announces itself in /proc/driver/nvidia/version (its /dev/nvidia* nodes
// are world-accessible by default, so there's no group to join). The
// open-source nouveau driver doesn't create that file and gets "cpu".
// detect() is pure, with the
// filesystem injected, so it stays testable under plain `node --test`.
"use strict";

const fs = require("node:fs");
const path = require("node:path");

// Returns { flavor: "cuda" | "rocm" | "cpu" | "rocm-no-access" }.
// "rocm-no-access" means there is an AMD GPU but this user can't open it:
// main.js shows the group fix with a "Use CPU instead" escape rather than
// silently running on the CPU. A GPU flavor picked in Settings that this
// computer doesn't have runs on the CPU instead, with `fallbackFrom` set
// to the picked flavor (main.js warns about it; Settings says why).
// In "auto", NVIDIA wins over AMD: a laptop with an AMD APU (which has
// /dev/kfd) and an NVIDIA card wants the NVIDIA card.
// KOTOBA_FLAVOR=cpu|rocm|cuda overrides everything (debugging); `choice`
// is the user's Settings -> "Speech engine runs on" pick (CHOICES).
const FLAVORS = ["cpu", "rocm", "cuda"];
const CHOICES = ["auto", ...FLAVORS];
const NVIDIA_DRIVER = "/proc/driver/nvidia/version";
// Flavors whose engine runs on a GPU (more engines, VRAM scaling).
const GPU_FLAVORS = ["rocm", "cuda"];

// The stored choice from settings.json: `computeDevice`, or the older
// `preferCpu: true` ("Use CPU instead") as "cpu".
function choiceFromSettings(settings = {}) {
  if (CHOICES.includes(settings.computeDevice)) return settings.computeDevice;
  return settings.preferCpu === true ? "cpu" : "auto";
}

// Which GPU kinds this computer has (whether or not this user can open them).
function hardware({ exists }) {
  return { cuda: exists(NVIDIA_DRIVER), rocm: exists("/dev/kfd") };
}

function rocmFlavor({ canAccess, renderNodes }) {
  return canAccess("/dev/kfd") && renderNodes().some(canAccess) ? "rocm" : "rocm-no-access";
}

/** @param {{ exists: Function, canAccess: Function, renderNodes: Function, env?: NodeJS.ProcessEnv, choice?: string }} host */
function detect({ exists, canAccess, renderNodes, env = {}, choice = "auto" }) {
  if (FLAVORS.includes(env.KOTOBA_FLAVOR)) return { flavor: env.KOTOBA_FLAVOR };
  const hw = hardware({ exists });
  if (choice === "cpu") return { flavor: "cpu" };
  if (choice === "cuda") return hw.cuda ? { flavor: "cuda" } : { flavor: "cpu", fallbackFrom: "cuda" };
  if (choice === "rocm") return hw.rocm ? { flavor: rocmFlavor({ canAccess, renderNodes }) } : { flavor: "cpu", fallbackFrom: "rocm" };
  if (hw.cuda) return { flavor: "cuda" };
  if (!hw.rocm) return { flavor: "cpu" };
  return { flavor: rocmFlavor({ canAccess, renderNodes }) };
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

// What gives a distro the C++ standard library's headers, by os-release ID.
// Debian's g++ and Arch's gcc bring libatomic along, which the ROCm torch
// needs too; Fedora's gcc-c++ doesn't.
/** @type {[RegExp, string][]} */
const CXX_INSTALL = [
  [/arch/, "sudo pacman -S --needed gcc"],
  [/fedora|rhel/, "sudo dnf install -y gcc-c++ libatomic"],
  [/debian|ubuntu/, "sudo apt install -y g++"],
];

// ROCm only: MIOpen compiles GPU kernels while it runs, against the system's
// C++ headers. Without them no voice ever loads, and all it says is
// "miopenStatusUnknownError" (#363). Returns the help to show, or null when
// they are there -- or on a distro not in CXX_INSTALL, which may keep them
// somewhere else: better to try than to stop a computer that works.
/** @param {{ osRelease?: Record<string, string>, list?: (dir: string) => string[], exists?: (p: string) => boolean }} [host] */
function missingCxxHeaders({ osRelease = {}, list = nodeList, exists = nodeExists } = {}) {
  const id = `${osRelease.ID || ""} ${osRelease.ID_LIKE || ""}`.toLowerCase();
  const command = CXX_INSTALL.find(([re]) => re.test(id))?.[1];
  if (!command) return null;
  const root = "/usr/include/c++";
  if (list(root).some((version) => exists(path.posix.join(root, version, "type_traits")))) return null;
  return {
    command,
    detail:
      "To make speech on an AMD GPU, Kotoba needs the C++ compiler’s files, and this computer doesn’t " +
      "have them. Install them with the command below. Or run Kotoba on the CPU instead: it works the " +
      "same, just slower.",
  };
}

function nodeList(dir) {
  try {
    return fs.readdirSync(dir);
  } catch {
    return [];
  }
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

// Windows (ADR 0037) is CPU only for now: there is no Windows lock file for
// the GPU flavors yet, and none of the Linux device checks apply.
function detectHost({ env = process.env, choice = "auto", platform = process.platform } = {}) {
  if (platform === "win32") return { flavor: "cpu" };
  return detect({ exists: nodeExists, canAccess: nodeCanAccess, renderNodes: nodeRenderNodes, env, choice });
}

// The choices Settings offers on this platform (Windows: CPU only) and the
// GPU kinds found, so the UI can mark a choice "not found on this computer".
function hostOptions({ platform = process.platform } = {}) {
  if (platform === "win32") return { choices: ["auto", "cpu"], hardware: { cuda: false, rocm: false } };
  return { choices: CHOICES, hardware: hardware({ exists: nodeExists }) };
}

// The warning main.js shows when a picked GPU isn't found.
function fallbackWarning(fallbackFrom) {
  const name = fallbackFrom === "cuda" ? "an NVIDIA GPU (CUDA)" : "an AMD GPU (ROCm)";
  return {
    message: "Kotoba is running on the CPU",
    detail:
      `Settings say to run the speech engine on ${name}, but Kotoba couldn't find one on this computer, ` +
      "so it's using the CPU instead. Everything works, just slower. You can change this in " +
      'Settings > Performance > "Speech engine runs on".',
  };
}

module.exports = { detect, detectHost, hostOptions, choiceFromSettings, fallbackWarning, permissionHelp, missingCxxHeaders, CHOICES, GPU_FLAVORS };
