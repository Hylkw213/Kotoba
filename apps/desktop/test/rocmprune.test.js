"use strict";
// A disk with room for any runtime, so these tests don't depend on the machine's free space (#253).
const plentyOfSpace = () => ({ bavail: 1e6, bsize: 1e6 });
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const {
  chipFromTargetVersion,
  chipFromOverride,
  detectTargets,
  isOtherChipFile,
  isOtherChipAotritonDir,
  prune,
  prunedInfo,
  servesTargets,
  PRUNED_MARKER,
} = require("../src/rocmprune");
const { createRuntime, venvPython } = require("../src/runtime");

function tmp() {
  return fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-rocmprune-test-"));
}

function write(file, text = "x") {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, text);
}

// A venv laid out like the ROCm torch wheel's, with real file names.
function fakeVenv(dir) {
  const site = path.join(dir, "lib", "python3.12", "site-packages");
  const lib = path.join(site, "torch", "lib");
  const files = [
    "hipblaslt/library/extop_gfx1100.co",
    "hipblaslt/library/extop_gfx942.co",
    "hipblaslt/library/TensileLibrary_BB_BB_HA_Bias_Aux_SAV_UA_Type_BB_HPA_Contraction_l_Ailk_Bjlk_Cijk_Dijk_gfx1100.dat",
    "hipblaslt/library/TensileLibrary_BB_BB_HA_Bias_Aux_SAV_UA_Type_BB_HPA_Contraction_l_Ailk_Bjlk_Cijk_Dijk_gfx942.dat",
    "hipblaslt/library/hipblasltExtOpLibrary.dat",
    "hipblaslt/library/TensileLiteLibrary_lazy_Mapping.dat",
    "rocblas/library/Kernels.so-000-gfx1100.hsaco",
    "rocblas/library/Kernels.so-000-gfx90a.hsaco",
    "rocblas/library/TensileLibrary_lazy_gfx1030.dat",
    "rocblas/library/TensileLibrary_Type_BB_HPA_Contraction_l_Ailk_Bjlk_Cijk_Dijk_fallback.dat",
    "hipsparselt/library/extop_gfx942.co",
    "aotriton.images/amd-gfx110x/flash/a.aks2",
    "aotriton.images/amd-gfx115x/flash/a.aks2",
    "aotriton.images/amd-gfx90a/flash/a.aks2",
    "aotriton.images/amd-gfx942/flash/a.aks2",
    "libMIOpen.so",
  ];
  for (const f of files) write(path.join(lib, f));
  write(path.join(site, "triton", "__init__.py"));
  write(path.join(site, "triton_rocm-3.8.0.dist-info", "METADATA"));
  write(path.join(site, "torch", "__init__.py"));
  write(path.join(site, "tritonclient", "__init__.py")); // not triton: stays
  return { site, lib };
}

function listAll(dir) {
  const out = [];
  const walk = (d) => {
    for (const n of fs.readdirSync(d)) {
      const p = path.join(d, n);
      if (fs.statSync(p).isDirectory()) walk(p);
      else out.push(path.relative(dir, p));
    }
  };
  walk(dir);
  return out.sort();
}

test("rocmprune: chip names from the kernel's gfx_target_version", () => {
  assert.equal(chipFromTargetVersion("110000"), "gfx1100");
  assert.equal(chipFromTargetVersion("90010"), "gfx90a");
  assert.equal(chipFromTargetVersion("90402"), "gfx942");
  assert.equal(chipFromTargetVersion("100306"), "gfx1036");
  assert.equal(chipFromTargetVersion("120001"), "gfx1201");
  assert.equal(chipFromTargetVersion("0"), null); // a CPU node
  assert.equal(chipFromTargetVersion("junk"), null);
});

test("rocmprune: chip names from HSA_OVERRIDE_GFX_VERSION", () => {
  assert.equal(chipFromOverride("10.3.0"), "gfx1030");
  assert.equal(chipFromOverride("11.0.0"), "gfx1100");
  assert.equal(chipFromOverride("9.0.10"), "gfx90a");
  assert.equal(chipFromOverride(undefined), null);
  assert.equal(chipFromOverride("11"), null);
});

test("rocmprune: detectTargets reads every GPU node and adds the override", () => {
  const nodesDir = path.join(tmp(), "nodes");
  write(path.join(nodesDir, "0", "properties"), "cpu_cores_count 16\nsimd_count 0\ngfx_target_version 0\n");
  write(path.join(nodesDir, "1", "properties"), "simd_count 168\ngfx_target_version 110000\nvendor_id 4098\n");
  write(path.join(nodesDir, "2", "properties"), "simd_count 4\ngfx_target_version 100306\n");
  assert.deepEqual(detectTargets({ nodesDir, env: {} }), ["gfx1036", "gfx1100"]);
  assert.deepEqual(detectTargets({ nodesDir, env: { HSA_OVERRIDE_GFX_VERSION: "10.3.0" } }), ["gfx1030", "gfx1036", "gfx1100"]);
});

test("rocmprune: detectTargets is empty without the amdgpu topology (nothing gets pruned)", () => {
  assert.deepEqual(detectTargets({ nodesDir: path.join(tmp(), "missing"), env: { HSA_OVERRIDE_GFX_VERSION: "11.0.0" } }), []);
});

test("rocmprune: which kernel files and aotriton dirs are for other chips", () => {
  assert.equal(isOtherChipFile("Kernels.so-000-gfx942.hsaco", ["gfx1100"]), true);
  assert.equal(isOtherChipFile("Kernels.so-000-gfx1100.hsaco", ["gfx1100"]), false);
  assert.equal(isOtherChipFile("TensileLibrary_lazy_gfx1101.dat", ["gfx1100"]), true);
  assert.equal(isOtherChipFile("extop_gfx90a.co", ["gfx90a"]), false);
  assert.equal(isOtherChipFile("hipblasltExtOpLibrary.dat", ["gfx1100"]), false);
  assert.equal(isOtherChipAotritonDir("amd-gfx110x", ["gfx1100"]), false);
  assert.equal(isOtherChipAotritonDir("amd-gfx110x", ["gfx1151"]), true);
  assert.equal(isOtherChipAotritonDir("amd-gfx115x", ["gfx1151"]), false);
  assert.equal(isOtherChipAotritonDir("amd-gfx90a", ["gfx90a"]), false);
  assert.equal(isOtherChipAotritonDir("amd-gfx942", ["gfx90a"]), true);
  assert.equal(isOtherChipAotritonDir("something-else", ["gfx1100"]), false);
});

test("rocmprune: prune keeps this GPU's kernels and shared files, drops the rest and triton", () => {
  const venv = tmp();
  const { lib } = fakeVenv(venv);
  const freed = prune(venv, ["gfx1100", "gfx1036"]);
  assert.ok(freed > 0);
  assert.deepEqual(listAll(lib), [
    "aotriton.images/amd-gfx110x/flash/a.aks2",
    "hipblaslt/library/TensileLibrary_BB_BB_HA_Bias_Aux_SAV_UA_Type_BB_HPA_Contraction_l_Ailk_Bjlk_Cijk_Dijk_gfx1100.dat",
    "hipblaslt/library/TensileLiteLibrary_lazy_Mapping.dat",
    "hipblaslt/library/extop_gfx1100.co",
    "hipblaslt/library/hipblasltExtOpLibrary.dat",
    "libMIOpen.so",
    "rocblas/library/Kernels.so-000-gfx1100.hsaco",
    "rocblas/library/TensileLibrary_Type_BB_HPA_Contraction_l_Ailk_Bjlk_Cijk_Dijk_fallback.dat",
  ]);
  const site = path.join(venv, "lib", "python3.12", "site-packages");
  assert.deepEqual(fs.readdirSync(site).sort(), ["torch", "tritonclient"]);
  assert.deepEqual(prunedInfo(venv), { kept: ["gfx1036", "gfx1100"], available: ["gfx1030", "gfx1100", "gfx90a", "gfx942"] });
});

test("rocmprune: pruning again keeps what the wheel originally supported", () => {
  const venv = tmp();
  fakeVenv(venv);
  prune(venv, ["gfx1100", "gfx90a"]);
  prune(venv, ["gfx1100"]);
  assert.deepEqual(prunedInfo(venv), { kept: ["gfx1100"], available: ["gfx1030", "gfx1100", "gfx90a", "gfx942"] });
});

test("rocmprune: a pruned venv serves its kept chips and chips the wheel never had", () => {
  const info = { kept: ["gfx1100"], available: ["gfx1030", "gfx1100", "gfx90a"] };
  assert.equal(servesTargets(info, ["gfx1100"]), true);
  assert.equal(servesTargets(info, ["gfx1100", "gfx1036"]), true, "an iGPU the wheel has no kernels for");
  assert.equal(servesTargets(info, ["gfx1030"]), false, "a supported GPU whose kernels were deleted");
  assert.equal(servesTargets({ kept: [], available: null }, ["gfx1100"]), false, "unreadable marker");
});

test("rocmprune: prune refuses an empty keep list", () => {
  const venv = tmp();
  fakeVenv(venv);
  assert.throws(() => prune(venv, []));
});

// The runtime side: install shrinks, readiness follows the GPU.

function setupRuntime() {
  const root = tmp();
  const lockDir = path.join(root, "locks");
  write(path.join(lockDir, "requirements-cpu.txt"), "torch==2.14.1+cpu\n");
  write(path.join(lockDir, "requirements-cpu-models.txt"), "torch==2.14.1+cpu\n");
  write(path.join(lockDir, "requirements-rocm.txt"), "torch==2.14.1+rocm7.2\n");
  write(path.join(lockDir, "requirements-nodeps.txt"), "kokoro==0.9.4\n");
  return { lockDir, baseDir: path.join(root, "runtime") };
}

function fakeRun() {
  const calls = [];
  const fn = async (cmd, args) => {
    calls.push({ cmd, args });
    if (args[0] === "venv") {
      write(venvPython(args.at(-1)), "");
      fakeVenv(args.at(-1));
    }
    return { code: 0, out: "" };
  };
  fn.calls = calls;
  return fn;
}

function rocmRuntime(ctx, gpuTargets, run = fakeRun()) {
  return createRuntime({ statfs: plentyOfSpace, ...ctx, flavor: "rocm", uv: "uv", run, platform: "linux", gpuTargets, log: () => {} });
}

test("runtime: a rocm install is shrunk to the detected GPUs before the smoke import", async () => {
  const ctx = setupRuntime();
  const run = fakeRun();
  const rt = rocmRuntime(ctx, ["gfx1100"], run);
  await rt.install();
  assert.equal(rt.isReady(), true);
  assert.deepEqual(prunedInfo(rt.venvDir).kept, ["gfx1100"]);
  assert.equal(fs.existsSync(path.join(rt.venvDir, "lib/python3.12/site-packages/triton")), false);
  assert.equal(rt.shrink(), 0, "nothing left to shrink");
});

test("runtime: no detected GPU, or the cpu flavor, means no shrinking", async () => {
  const ctx = setupRuntime();
  const rt = rocmRuntime(ctx, []);
  await rt.install();
  assert.equal(prunedInfo(rt.venvDir), null);
  assert.equal(fs.existsSync(path.join(rt.venvDir, "lib/python3.12/site-packages/triton")), true);

  const cpu = createRuntime({ statfs: plentyOfSpace, ...setupRuntime(), flavor: "cpu", uv: "uv", run: fakeRun(), platform: "linux", gpuTargets: ["gfx1100"] });
  await cpu.install();
  assert.equal(prunedInfo(cpu.venvDir), null);
});

test("runtime: a ready venv from before shrinking is shrunk in place by shrink()", async () => {
  const ctx = setupRuntime();
  await rocmRuntime(ctx, []).install();
  const rt = rocmRuntime(ctx, ["gfx1100"]);
  assert.equal(rt.isReady(), true);
  assert.ok(rt.shrink() > 0);
  assert.deepEqual(prunedInfo(rt.venvDir).kept, ["gfx1100"]);
  assert.equal(rt.isReady(), true);
});

test("runtime: shrink() never throws (and leaves no marker) when pruning fails", async () => {
  const ctx = setupRuntime();
  await rocmRuntime(ctx, []).install();
  const rt = createRuntime({ statfs: plentyOfSpace, statfs: plentyOfSpace,
    ...ctx,
    flavor: "rocm",
    uv: "uv",
    run: fakeRun(),
    platform: "linux",
    gpuTargets: ["gfx1100"],
    log: () => {},
    pruneImpl: () => {
      throw new Error("EACCES");
    },
  });
  assert.equal(rt.shrink(), 0);
  assert.equal(prunedInfo(rt.venvDir), null);
});

test("runtime: a venv shrunk for another GPU isn't ready and is rebuilt from scratch", async () => {
  const ctx = setupRuntime();
  await rocmRuntime(ctx, ["gfx1030"]).install();
  const run = fakeRun();
  const rt = rocmRuntime(ctx, ["gfx1100"], run);
  assert.equal(rt.isReady(), false);
  await rt.install();
  assert.equal(run.calls.filter((c) => c.args[0] === "venv").length, 1, "a new venv, not a sync into the shrunk one");
  assert.deepEqual(prunedInfo(rt.venvDir).kept, ["gfx1100"]);
  assert.equal(rt.isReady(), true);
  // An iGPU switched on later, which the wheel had no kernels for: still fine.
  assert.equal(rocmRuntime(ctx, ["gfx1036", "gfx1100"]).isReady(), true);
  assert.equal(fs.existsSync(path.join(rt.venvDir, PRUNED_MARKER)), true);
});
