// Shrinks the ROCm runtime to this computer's GPUs. The ROCm torch wheel
// bundles GPU kernels for every AMD chip it supports (datacenter MI cards,
// RDNA2/3/4, Strix), and the venv comes to ~16 GB; most of that is kernel
// files for chips this computer doesn't have (hipBLASLt alone carries ~3 GB
// for the MI300's gfx942). ROCm's libraries look up the files for the GPU
// they find at runtime and never open the others, so after the install
// every per-chip kernel file for a chip that isn't here is deleted, along
// with triton (torch.compile's compiler: Kotoba never compiles, and
// `import torch` doesn't need it). That takes the venv to about 9 GB.
//
// What gets deleted is per-chip files only: under torch/lib,
// {hipblaslt,rocblas,hipsparselt}/library/*<gfxNNNN>* and
// aotriton.images/amd-<gfxNNNx>/. Files with no chip in their name, and the
// big shared libraries (each one a single file holding code for every chip),
// stay.
//
// The chips kept, and every chip the wheel had kernels for, are written to
// the venv (PRUNED_MARKER, JSON); runtime.js treats a pruned venv as not
// ready once a GPU appears that the wheel supported but the venv no longer
// does (a new card, or HSA_OVERRIDE_GFX_VERSION), and rebuilds it. A chip
// the wheel never supported (an iGPU switched on later) changes nothing.
//
// Pure apart from the injected `fs`, so it's tested on temp dirs.
"use strict";

const nodeFs = require("node:fs");
const path = require("node:path");

const PRUNED_MARKER = ".kotoba-gpu-targets";
const KERNEL_DIRS = ["hipblaslt/library", "rocblas/library", "hipsparselt/library"];
const AOTRITON_DIR = "aotriton.images";
const KFD_NODES = "/sys/class/kfd/kfd/topology/nodes";

// A chip name in a file name: gfx + hex digits, not glued to other letters
// or digits ("..._gfx1100.co", "Kernels.so-000-gfx90a.hsaco").
const CHIP_RE = /(?<![0-9a-z])gfx[0-9a-f]+(?![0-9a-z])/g;

// The kernel's gfx_target_version (110000, 90010) or an
// HSA_OVERRIDE_GFX_VERSION ("11.0.0", "9.0.10") as a chip name: major,
// then minor and stepping as one hex digit each (gfx1100, gfx90a).
function chipName(major, minor, step) {
  if (![major, minor, step].every((n) => Number.isInteger(n) && n >= 0) || major === 0 || minor > 15 || step > 15) return null;
  return `gfx${major}${minor.toString(16)}${step.toString(16)}`;
}

function chipFromTargetVersion(v) {
  const n = Number(v);
  if (!Number.isInteger(n) || n <= 0) return null;
  return chipName(Math.floor(n / 10000), Math.floor(n / 100) % 100, n % 100);
}

function chipFromOverride(s) {
  const m = /^\s*(\d+)\.(\d+)\.(\d+)\s*$/.exec(s || "");
  return m ? chipName(Number(m[1]), Number(m[2]), Number(m[3])) : null;
}

// The AMD GPUs this computer has, as chip names, from the amdgpu driver's
// topology (CPU nodes report 0 and are skipped), plus the chip
// HSA_OVERRIDE_GFX_VERSION makes ROCm use instead. [] when unknown: then
// nothing is pruned.
function detectTargets({ fs = nodeFs, env = process.env, nodesDir = KFD_NODES } = {}) {
  const chips = new Set();
  let nodes = [];
  try {
    nodes = fs.readdirSync(nodesDir);
  } catch {
    return [];
  }
  for (const node of nodes) {
    try {
      const props = fs.readFileSync(path.join(nodesDir, node, "properties"), "utf8");
      const m = /^gfx_target_version\s+(\d+)\s*$/m.exec(props);
      const chip = m && chipFromTargetVersion(m[1]);
      if (chip) chips.add(chip);
    } catch {
      // a node without properties: skip it
    }
  }
  const override = chipFromOverride(env.HSA_OVERRIDE_GFX_VERSION);
  if (chips.size && override) chips.add(override);
  return [...chips].sort();
}

// Whether a kernel file is for none of `keep`. Files naming no chip are kept.
function isOtherChipFile(name, keep) {
  const chips = name.match(CHIP_RE);
  return Boolean(chips) && !chips.some((c) => keep.includes(c));
}

// aotriton names its directories per chip family: amd-gfx110x is
// gfx1100..gfx110f, amd-gfx90a just gfx90a.
function isOtherChipAotritonDir(name, keep) {
  const m = /^amd-(gfx[0-9a-fx]+)$/.exec(name);
  if (!m) return false;
  const family = m[1];
  const prefix = family.replace(/x+$/, "");
  const wildcard = prefix.length < family.length;
  return !keep.some((c) => (wildcard ? c.startsWith(prefix) && c.length === family.length : c === family));
}

// site-packages of a Linux venv (lib/python3.X/site-packages).
function sitePackages(venvDir, fs = nodeFs) {
  const lib = path.join(venvDir, "lib");
  const py = fs.readdirSync(lib).find((n) => /^python3\.\d+$/.test(n));
  if (!py) throw new Error(`no lib/python3.X in ${venvDir}`);
  return path.join(lib, py, "site-packages");
}

// Deletes the other chips' kernels and triton from `venvDir`, then writes
// PRUNED_MARKER. Returns the bytes freed. Never called with `keep` empty.
// Run twice, the second run finds only `keep`'s kernels, so `available`
// is carried over from the first.
function prune(venvDir, keep, { fs = nodeFs } = {}) {
  if (!keep.length) throw new Error("prune: no GPU targets to keep");
  const site = sitePackages(venvDir, fs);
  const torchLib = path.join(site, "torch", "lib");
  let freed = 0;
  const size = (p) => {
    const st = fs.lstatSync(p);
    if (!st.isDirectory()) return st.size;
    return fs.readdirSync(p).reduce((n, c) => n + size(path.join(p, c)), 0);
  };
  const remove = (p) => {
    freed += size(p);
    fs.rmSync(p, { recursive: true, force: true });
  };

  const available = new Set(prunedInfo(venvDir, { fs })?.available || []);
  for (const rel of KERNEL_DIRS) {
    const dir = path.join(torchLib, rel);
    if (!fs.existsSync(dir)) continue;
    for (const name of fs.readdirSync(dir)) {
      for (const chip of name.match(CHIP_RE) || []) available.add(chip);
      if (isOtherChipFile(name, keep)) remove(path.join(dir, name));
    }
  }
  const aotriton = path.join(torchLib, AOTRITON_DIR);
  if (fs.existsSync(aotriton)) {
    for (const name of fs.readdirSync(aotriton)) {
      if (isOtherChipAotritonDir(name, keep)) remove(path.join(aotriton, name));
    }
  }
  // triton (the ROCm wheel is triton-rocm): the package and its metadata,
  // so importlib.metadata and torch's has_triton() agree it's absent.
  for (const name of fs.readdirSync(site)) {
    if (name === "triton" || /^triton(_rocm)?-[^/]*\.dist-info$/.test(name)) remove(path.join(site, name));
  }
  const info = { kept: [...keep].sort(), available: [...available].sort() };
  fs.writeFileSync(path.join(venvDir, PRUNED_MARKER), `${JSON.stringify(info)}\n`);
  return freed;
}

// { kept, available } for a pruned venv, or null if it never was pruned.
function prunedInfo(venvDir, { fs = nodeFs } = {}) {
  let info;
  try {
    info = JSON.parse(fs.readFileSync(path.join(venvDir, PRUNED_MARKER), "utf8"));
  } catch (e) {
    if (e.code === "ENOENT") return null;
    // Unreadable: assume the worst (only `kept` works, any chip may need more).
    return { kept: [], available: null };
  }
  return { kept: info.kept || [], available: info.available || null };
}

// Whether a venv pruned per `info` still works with `targets`: every chip
// here is kept, or is one the wheel had nothing for anyway.
function servesTargets(info, targets) {
  return targets.every((c) => info.kept.includes(c) || (info.available !== null && !info.available.includes(c)));
}

module.exports = {
  PRUNED_MARKER,
  chipFromTargetVersion,
  chipFromOverride,
  detectTargets,
  isOtherChipFile,
  isOtherChipAotritonDir,
  prune,
  prunedInfo,
  servesTargets,
};
