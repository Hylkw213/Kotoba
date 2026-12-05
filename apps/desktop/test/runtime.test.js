"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { createRuntime, runtimeKey } = require("../src/runtime");

// Real temp dirs for the lock files and runtime base (the module's job is
// mostly "manage these directories"); run() is a recording fake, so no uv
// or python ever executes.
function setup({ cpu = "torch==2.14.1+cpu\n", rocm = "torch==2.14.1+rocm7.2\n", nodeps = "kokoro==0.9.4\n" } = {}) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-runtime-test-"));
  const lockDir = path.join(root, "locks");
  fs.mkdirSync(lockDir);
  fs.writeFileSync(path.join(lockDir, "requirements-cpu.txt"), cpu);
  fs.writeFileSync(path.join(lockDir, "requirements-rocm.txt"), rocm);
  fs.writeFileSync(path.join(lockDir, "requirements-nodeps.txt"), nodeps);
  return { lockDir, baseDir: path.join(root, "runtime") };
}

function recordingRun(failOn = null) {
  const calls = [];
  const fn = async (cmd, args, opts) => {
    calls.push({ cmd, args, opts });
    if (failOn && failOn({ cmd, args })) return { code: 2, out: "boom" };
    if (args[0] === "venv") fs.mkdirSync(args.at(-1), { recursive: true }); // as real `uv venv` does
    return { code: 0, out: "" };
  };
  fn.calls = calls;
  return fn;
}

test("runtime: key depends on flavor and lock file contents", () => {
  assert.notEqual(runtimeKey("cpu", ["a", "b"]), runtimeKey("rocm", ["a", "b"]));
  assert.notEqual(runtimeKey("cpu", ["a", "b"]), runtimeKey("cpu", ["a", "c"]));
  assert.notEqual(runtimeKey("cpu", ["ab", ""]), runtimeKey("cpu", ["a", "b"]));
  assert.match(runtimeKey("cpu", ["a"]), /^cpu-[0-9a-f]{12}$/);
});

test("runtime: rejects an unknown flavor", () => {
  const { lockDir, baseDir } = setup();
  assert.throws(() => createRuntime({ baseDir, flavor: "rocm-no-access", lockDir, uv: "uv", run: recordingRun() }));
});

test("runtime: install runs venv, sync with the flavor's torch backend, nodeps, smoke import, then marks ready", async () => {
  const { lockDir, baseDir } = setup();
  const run = recordingRun();
  const rt = createRuntime({ baseDir, flavor: "rocm", lockDir, uv: "/res/bin/uv", run });
  assert.equal(rt.isReady(), false);
  await rt.install();
  assert.equal(rt.isReady(), true);

  const [venv, sync, nodeps, smoke] = run.calls;
  assert.equal(venv.cmd, "/res/bin/uv");
  assert.deepEqual(venv.args.slice(0, 5), ["venv", "--quiet", "--python", "3.12", "--managed-python"]);
  assert.equal(venv.args[5], rt.venvDir);
  assert.deepEqual(sync.args.slice(0, 2), ["pip", "sync"]);
  assert.ok(sync.args.includes("--require-hashes"));
  assert.equal(sync.args[sync.args.indexOf("--torch-backend") + 1], "rocm7.2");
  assert.equal(sync.args.at(-1), path.join(lockDir, "requirements-rocm.txt"));
  assert.ok(nodeps.args.includes("--no-deps"));
  assert.equal(nodeps.args.at(-1), path.join(lockDir, "requirements-nodeps.txt"));
  assert.equal(smoke.cmd, rt.python);
  // uv state stays under the runtime dir, and user config is ignored.
  assert.equal(venv.opts.env.UV_PYTHON_INSTALL_DIR, path.join(baseDir, "python"));
  assert.equal(venv.opts.env.UV_CACHE_DIR, path.join(baseDir, "cache"));
  assert.equal(venv.opts.env.UV_NO_CONFIG, "1");
});

test("runtime: cpu flavor uses the cpu torch backend and lock file", async () => {
  const { lockDir, baseDir } = setup();
  const run = recordingRun();
  await createRuntime({ baseDir, flavor: "cpu", lockDir, uv: "uv", run }).install();
  const sync = run.calls[1];
  assert.equal(sync.args[sync.args.indexOf("--torch-backend") + 1], "cpu");
  assert.equal(sync.args.at(-1), path.join(lockDir, "requirements-cpu.txt"));
});

test("runtime: a failed step throws with its output and leaves the venv not ready", async () => {
  const { lockDir, baseDir } = setup();
  const run = recordingRun(({ args }) => args[1] === "sync");
  const rt = createRuntime({ baseDir, flavor: "cpu", lockDir, uv: "uv", run });
  await assert.rejects(rt.install(), /Installing Python packages failed \(exit 2\):\nboom/);
  assert.equal(rt.isReady(), false);
});

test("runtime: a failed smoke import throws and leaves the venv not ready", async () => {
  const { lockDir, baseDir } = setup();
  const run = recordingRun(({ args }) => args[0] === "-c");
  const rt = createRuntime({ baseDir, flavor: "cpu", lockDir, uv: "uv", run });
  await assert.rejects(rt.install(), /doesn't work/);
  assert.equal(rt.isReady(), false);
});

test("runtime: install wipes a half-built venv from an interrupted attempt", async () => {
  const { lockDir, baseDir } = setup();
  const rt = createRuntime({ baseDir, flavor: "cpu", lockDir, uv: "uv", run: recordingRun() });
  fs.mkdirSync(rt.venvDir, { recursive: true });
  fs.writeFileSync(path.join(rt.venvDir, "leftover"), "x");
  await rt.install();
  assert.equal(fs.existsSync(path.join(rt.venvDir, "leftover")), false);
});

test("runtime: changed lock files mean a new venv dir, so the old one isn't ready", async () => {
  const a = setup();
  const rt1 = createRuntime({ baseDir: a.baseDir, flavor: "cpu", lockDir: a.lockDir, uv: "uv", run: recordingRun() });
  await rt1.install();
  fs.writeFileSync(path.join(a.lockDir, "requirements-cpu.txt"), "torch==2.9.2+cpu\n");
  const rt2 = createRuntime({ baseDir: a.baseDir, flavor: "cpu", lockDir: a.lockDir, uv: "uv", run: recordingRun() });
  assert.notEqual(rt2.venvDir, rt1.venvDir);
  assert.equal(rt2.isReady(), false);
});

test("runtime: gc removes other venvs and uv's cache, keeps the current venv and python", async () => {
  const { lockDir, baseDir } = setup();
  const rt = createRuntime({ baseDir, flavor: "cpu", lockDir, uv: "uv", run: recordingRun() });
  await rt.install();
  for (const d of ["venv-rocm-0123456789ab", "cache", "python"]) fs.mkdirSync(path.join(baseDir, d), { recursive: true });
  assert.deepEqual(rt.gc(), []);
  assert.deepEqual(fs.readdirSync(baseDir).sort(), [path.basename(rt.venvDir), "python"].sort());
});

test("runtime: gc never throws when a removal fails (Windows EPERM on a locked file)", async () => {
  const { lockDir, baseDir } = setup();
  const rt = createRuntime({ baseDir, flavor: "cpu", lockDir, uv: "uv", run: recordingRun() });
  await rt.install();
  for (const d of ["venv-rocm-0123456789ab", "cache"]) fs.mkdirSync(path.join(baseDir, d), { recursive: true });
  const rm = (p, opts) => {
    if (path.basename(p) === "cache") throw Object.assign(new Error("EPERM, Permission denied"), { code: "EPERM" });
    fs.rmSync(p, opts);
  };
  assert.deepEqual(rt.gc({ rm }), ["cache: EPERM"]);
  // The other venv still went; the cache waits for the next start.
  assert.deepEqual(fs.readdirSync(baseDir).sort(), ["cache", path.basename(rt.venvDir)].sort());
});
