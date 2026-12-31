"use strict";
// A disk with room for any runtime, so these tests don't depend on the machine's free space (#253).
const plentyOfSpace = () => ({ bavail: 1e6, bsize: 1e6 });
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const crypto = require("node:crypto");
const { createRuntime, createModelPackages, hasRuntime, runtimeKey, venvPython } = require("../src/runtime");

// Real temp dirs for the lock files and runtime base (the module's job is
// mostly "manage these directories"); run() is a recording fake, so no uv
// or python ever executes.
function setup({ cpu = "onnxruntime==1.0\n", models = "torch==2.14.1+cpu\n", rocm = "torch==2.14.1+rocm7.2\n", nodeps = "kokoro==0.9.4\n" } = {}) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-runtime-test-"));
  const lockDir = path.join(root, "locks");
  fs.mkdirSync(lockDir);
  fs.writeFileSync(path.join(lockDir, "requirements-cpu.txt"), cpu);
  fs.writeFileSync(path.join(lockDir, "requirements-cpu-models.txt"), models);
  fs.writeFileSync(path.join(lockDir, "requirements-rocm.txt"), rocm);
  fs.writeFileSync(path.join(lockDir, "requirements-nodeps.txt"), nodeps);
  return { lockDir, baseDir: path.join(root, "runtime") };
}

function recordingRun(failOn = null) {
  const calls = [];
  const fn = async (cmd, args, opts) => {
    calls.push({ cmd, args, opts });
    if (failOn && failOn({ cmd, args, calls })) return { code: 2, out: "boom" };
    if (args[0] === "venv") {
      // as real `uv venv` does
      const py = venvPython(args.at(-1));
      fs.mkdirSync(path.dirname(py), { recursive: true });
      fs.writeFileSync(py, "");
    }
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
  assert.throws(() => createRuntime({ statfs: plentyOfSpace, baseDir, flavor: "rocm-no-access", lockDir, uv: "uv", run: recordingRun() }));
});

test("runtime: install runs venv, sync with the flavor's torch backend, nodeps, smoke import, then marks ready", async () => {
  const { lockDir, baseDir } = setup();
  const run = recordingRun();
  const rt = createRuntime({ statfs: plentyOfSpace, baseDir, flavor: "rocm", lockDir, uv: "/res/bin/uv", run });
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
  await createRuntime({ statfs: plentyOfSpace, baseDir, flavor: "cpu", lockDir, uv: "uv", run }).install();
  const sync = run.calls[1];
  assert.equal(sync.args[sync.args.indexOf("--torch-backend") + 1], "cpu");
  assert.equal(sync.args.at(-1), path.join(lockDir, "requirements-cpu.txt"));
});

test("runtime: the cpu flavor has no PyTorch and no kokoro package, the gpu flavors check for both", async () => {
  const { lockDir, baseDir } = setup();
  const cpu = recordingRun();
  await createRuntime({ statfs: plentyOfSpace, baseDir, flavor: "cpu", lockDir, uv: "uv", run: cpu }).install();
  assert.deepEqual(cpu.calls.map((c) => c.args[0]), ["venv", "pip", "-c"], "no --no-deps step");
  assert.doesNotMatch(cpu.calls.at(-1).args[1], /torch|kokoro/);
  const rocm = recordingRun();
  await createRuntime({ statfs: plentyOfSpace, baseDir, flavor: "rocm", lockDir, uv: "uv", run: rocm }).install();
  assert.match(rocm.calls.at(-1).args[1], /torch.*kokoro/);
});

test("model packages: installed next to the venv with the locked hashes, then kept by gc until their lock changes", async () => {
  const { lockDir, baseDir } = setup();
  const run = recordingRun();
  const rt = createRuntime({ statfs: plentyOfSpace, baseDir, flavor: "cpu", lockDir, uv: "uv", run });
  await rt.install();
  const opts = { baseDir, lockDir, uv: "uv", run, python: rt.python, log: () => {} };
  const pk = createModelPackages(opts);
  assert.equal(pk.isReady(), false);
  run.calls.length = 0;
  fs.mkdirSync(pk.dir, { recursive: true }); // what uv would fill
  const origRun = run;
  const filling = async (cmd, args, o) => {
    if (args[0] === "pip") fs.mkdirSync(args[args.indexOf("--target") + 1], { recursive: true });
    return origRun(cmd, args, o);
  };
  await createModelPackages({ ...opts, run: filling }).install();
  const [install, smoke] = run.calls;
  assert.equal(install.args[install.args.indexOf("--target") + 1], pk.dir);
  assert.equal(install.args[install.args.indexOf("--python") + 1], rt.python);
  assert.ok(install.args.includes("--require-hashes") && install.args.includes("--no-deps"));
  assert.equal(install.args.at(-1), path.join(lockDir, "requirements-cpu-models.txt"));
  assert.equal(smoke.opts.env.PYTHONPATH, pk.dir);
  assert.equal(pk.isReady(), true);
  assert.equal(fs.existsSync(`${pk.dir}.partial`), false);

  // Another base (an app update) keeps them; another lock of theirs doesn't.
  fs.writeFileSync(path.join(lockDir, "requirements-cpu.txt"), "onnxruntime==2.0\n");
  createRuntime({ statfs: plentyOfSpace, baseDir, flavor: "cpu", lockDir, uv: "uv", run }).gc();
  assert.equal(pk.isReady(), true);
  fs.writeFileSync(path.join(lockDir, "requirements-cpu-models.txt"), "torch==3\n");
  createRuntime({ statfs: plentyOfSpace, baseDir, flavor: "cpu", lockDir, uv: "uv", run }).gc();
  assert.equal(fs.existsSync(pk.dir), false);
});

test("model packages: a failed install isn't ready, and keeps what was downloaded", async () => {
  const { lockDir, baseDir } = setup();
  const pk = createModelPackages({ baseDir, lockDir, uv: "uv", run: recordingRun(() => true), python: "py", log: () => {} });
  await assert.rejects(pk.install(), /Installing Python packages failed/);
  assert.equal(pk.isReady(), false);
  assert.equal(fs.existsSync(`${pk.dir}.partial`), true);
});

test("model packages: gc on a gpu flavor removes the cpu's", () => {
  const { lockDir, baseDir } = setup();
  fs.mkdirSync(path.join(baseDir, "models-cpu-0123456789ab"), { recursive: true });
  createRuntime({ statfs: plentyOfSpace, baseDir, flavor: "rocm", lockDir, uv: "uv", run: recordingRun() }).gc();
  assert.deepEqual(fs.readdirSync(baseDir), []);
});

test("runtime: a failed step throws with its output and leaves the venv not ready", async () => {
  const { lockDir, baseDir } = setup();
  const run = recordingRun(({ args }) => args[1] === "sync");
  const rt = createRuntime({ statfs: plentyOfSpace, baseDir, flavor: "cpu", lockDir, uv: "uv", run });
  await assert.rejects(rt.install(), /Installing Python packages failed \(exit 2\):\nboom/);
  assert.equal(rt.isReady(), false);
});

test("runtime: a failed smoke import throws and leaves the venv not ready", async () => {
  const { lockDir, baseDir } = setup();
  const run = recordingRun(({ args }) => args[0] === "-c");
  const rt = createRuntime({ statfs: plentyOfSpace, baseDir, flavor: "cpu", lockDir, uv: "uv", run });
  await assert.rejects(rt.install(), /doesn't work/);
  assert.equal(rt.isReady(), false);
});

test("runtime: install wipes a venv dir that has no python yet (interrupted before uv venv finished)", async () => {
  const { lockDir, baseDir } = setup();
  const rt = createRuntime({ statfs: plentyOfSpace, baseDir, flavor: "cpu", lockDir, uv: "uv", run: recordingRun() });
  fs.mkdirSync(rt.venvDir, { recursive: true });
  fs.writeFileSync(path.join(rt.venvDir, "leftover"), "x");
  await rt.install();
  assert.equal(fs.existsSync(path.join(rt.venvDir, "leftover")), false);
});

test("runtime: changed lock files mean a new venv dir, so the old one isn't ready", async () => {
  const a = setup();
  const rt1 = createRuntime({ statfs: plentyOfSpace, baseDir: a.baseDir, flavor: "cpu", lockDir: a.lockDir, uv: "uv", run: recordingRun() });
  await rt1.install();
  fs.writeFileSync(path.join(a.lockDir, "requirements-cpu.txt"), "torch==2.9.2+cpu\n");
  const rt2 = createRuntime({ statfs: plentyOfSpace, baseDir: a.baseDir, flavor: "cpu", lockDir: a.lockDir, uv: "uv", run: recordingRun() });
  assert.notEqual(rt2.venvDir, rt1.venvDir);
  assert.equal(rt2.isReady(), false);
});

test("runtime: gc removes other venvs and uv's cache, keeps the current venv and python", async () => {
  const { lockDir, baseDir } = setup();
  const rt = createRuntime({ statfs: plentyOfSpace, baseDir, flavor: "cpu", lockDir, uv: "uv", run: recordingRun() });
  await rt.install();
  for (const d of ["venv-rocm-0123456789ab", "cache", "python"]) fs.mkdirSync(path.join(baseDir, d), { recursive: true });
  assert.deepEqual(rt.gc(), []);
  assert.deepEqual(fs.readdirSync(baseDir).sort(), [path.basename(rt.venvDir), "python"].sort());
});

test("runtime: gc keeps the last other flavor's ready runtime, so switching back downloads nothing (#201)", async () => {
  const { lockDir, baseDir } = setup();
  const cpu = createRuntime({ statfs: plentyOfSpace, baseDir, flavor: "cpu", lockDir, uv: "uv", run: recordingRun() });
  await cpu.install();
  const models = createModelPackages({ baseDir, lockDir, uv: "uv", run: recordingRun(), python: cpu.python, log: () => {} });
  fs.mkdirSync(models.dir, { recursive: true });
  const rocm = createRuntime({ statfs: plentyOfSpace, baseDir, flavor: "rocm", lockDir, uv: "uv", run: recordingRun() });
  await rocm.install();
  // An unfinished or out-of-date runtime of another flavor still goes.
  fs.mkdirSync(path.join(baseDir, "venv-cuda-0123456789ab"), { recursive: true });
  fs.mkdirSync(path.join(baseDir, "venv-cpu-0123456789ab"), { recursive: true });

  assert.deepEqual(rocm.gc(), []);
  assert.equal(cpu.isReady(), true);
  assert.equal(fs.existsSync(models.dir), true);
  assert.deepEqual(
    fs.readdirSync(baseDir).filter((n) => n.startsWith("venv-")).sort(),
    [path.basename(cpu.venvDir), path.basename(rocm.venvDir)].sort(),
  );

  // And back: the rocm one stays too.
  assert.deepEqual(cpu.gc(), []);
  assert.equal(rocm.isReady(), true);

  // Not once its lock files change: then it would be rebuilt anyway.
  fs.writeFileSync(path.join(lockDir, "requirements-rocm.txt"), "torch==2.15+rocm7.2\n");
  cpu.gc();
  assert.equal(fs.existsSync(rocm.venvDir), false);
});

test("runtime: gc leaves a graphics card's runtime alone that is still being installed", async () => {
  const { lockDir, baseDir } = setup();
  const cpu = createRuntime({ statfs: plentyOfSpace, baseDir, flavor: "cpu", lockDir, uv: "uv", run: recordingRun() });
  assert.equal(hasRuntime(baseDir), false);
  await cpu.install();
  assert.equal(hasRuntime(baseDir), true);
  const rocm = createRuntime({ statfs: plentyOfSpace, baseDir, flavor: "rocm", lockDir, uv: "uv", run: recordingRun() });
  const half = path.basename(rocm.venvDir);
  for (const d of [half, "venv-cuda-0123456789ab", "cache", "downloads"]) fs.mkdirSync(path.join(baseDir, d), { recursive: true });
  cpu.gc({ installing: half });
  assert.deepEqual(fs.readdirSync(baseDir).sort(), [path.basename(cpu.venvDir), half, "cache", "downloads"].sort());
  cpu.gc();
  assert.deepEqual(fs.readdirSync(baseDir), [path.basename(cpu.venvDir)]);
});

test("runtime: gc never throws when a removal fails (Windows EPERM on a locked file)", async () => {
  const { lockDir, baseDir } = setup();
  const rt = createRuntime({ statfs: plentyOfSpace, baseDir, flavor: "cpu", lockDir, uv: "uv", run: recordingRun() });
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

test("runtime: an interrupted install's venv is reused (synced in place), not wiped", async () => {
  const { lockDir, baseDir } = setup();
  const run = recordingRun();
  const rt = createRuntime({ statfs: plentyOfSpace, baseDir, flavor: "cpu", lockDir, uv: "uv", run });
  // What a run closed during `uv pip sync` leaves: a venv with python and
  // some packages, no ready marker.
  fs.mkdirSync(path.dirname(rt.python), { recursive: true });
  fs.writeFileSync(rt.python, "");
  fs.writeFileSync(path.join(rt.venvDir, "already-installed"), "x");
  const seen = [];
  await rt.install({ onProgress: (p) => seen.push(p) });
  assert.equal(rt.isReady(), true);
  assert.ok(!run.calls.some((c) => c.args[0] === "venv"), "no new venv");
  assert.equal(fs.existsSync(path.join(rt.venvDir, "already-installed")), true);
  assert.equal(seen[0].resumed, true);
});

test("runtime: a reused venv that fails the smoke import is rebuilt from scratch, once", async () => {
  const { lockDir, baseDir } = setup();
  let smokes = 0;
  const run = recordingRun(({ args }) => args[0] === "-c" && ++smokes === 1);
  const rt = createRuntime({ statfs: plentyOfSpace, baseDir, flavor: "cpu", lockDir, uv: "uv", run });
  fs.mkdirSync(path.dirname(rt.python), { recursive: true });
  fs.writeFileSync(rt.python, "");
  fs.writeFileSync(path.join(rt.venvDir, "broken"), "x");
  await rt.install();
  assert.equal(rt.isReady(), true);
  assert.equal(fs.existsSync(path.join(rt.venvDir, "broken")), false);
  assert.equal(run.calls.filter((c) => c.args[0] === "venv").length, 1);
});

test("runtime: a fresh venv that fails the smoke import isn't retried", async () => {
  const { lockDir, baseDir } = setup();
  const run = recordingRun(({ args }) => args[0] === "-c");
  const rt = createRuntime({ statfs: plentyOfSpace, baseDir, flavor: "cpu", lockDir, uv: "uv", run });
  await assert.rejects(rt.install(), /doesn't work/);
  assert.equal(run.calls.filter((c) => c.args[0] === "-c").length, 1);
});

// A lock file with a real-looking torch block, and a fake PyTorch index +
// file server behind `fetchImpl`.
const WHEEL = Buffer.from("pretend this is torch, 6 GB of it".repeat(50));
const WHEEL_SHA = crypto.createHash("sha256").update(WHEEL).digest("hex");
const WHEEL_NAME = "torch-2.14.1+cpu-cp312-cp312-manylinux_2_28_x86_64.whl";
const LOCK = [
  "numpy==2.5.5 \\",
  "    --hash=sha256:" + "a".repeat(64),
  "    # via torch",
  "torch==2.14.1+cpu \\",
  "    --hash=sha256:" + "b".repeat(64) + " \\",
  "    --hash=sha256:" + WHEEL_SHA,
  "    # via -r requirements.in",
  "",
].join("\n");

function fakeIndex({ failIndex = false } = {}) {
  const requests = [];
  const fetchImpl = async (url, opts = {}) => {
    const range = opts.headers?.Range;
    requests.push({ url, range });
    if (url.endsWith("/whl/cpu/torch/")) {
      if (failIndex) throw new TypeError("fetch failed");
      const other = "torch-2.14.1+cpu-cp312-cp312-win_amd64.whl";
      return new Response(
        `<a href="https://files.example/whl/cpu/${encodeURIComponent(other)}#sha256=${"b".repeat(64)}">x</a>\n` +
          `<a href="https://files.example/whl/cpu/${encodeURIComponent(WHEEL_NAME)}#sha256=${WHEEL_SHA}">x</a>`,
      );
    }
    if (url.startsWith("https://files.example/")) {
      const m = /bytes=(\d+)-(\d*)/.exec(range || "");
      if (!m) return new Response(WHEEL);
      const start = +m[1];
      const end = m[2] ? +m[2] : WHEEL.length - 1;
      return new Response(WHEEL.subarray(start, end + 1), { status: 206, headers: { "content-range": `bytes ${start}-${end}/${WHEEL.length}` } });
    }
    return new Response("nope", { status: 404 });
  };
  fetchImpl.requests = requests;
  return fetchImpl;
}

test("runtime: big wheels are downloaded first and given to uv as hashed local files", async () => {
  const { lockDir, baseDir } = setup({ cpu: LOCK });
  const run = recordingRun();
  const fetchImpl = fakeIndex();
  const rt = createRuntime({ statfs: plentyOfSpace, baseDir, flavor: "cpu", lockDir, uv: "uv", run, fetchImpl, log: () => {} });
  const seen = [];
  await rt.install({ onProgress: (p) => seen.push(p) });
  assert.equal(rt.isReady(), true);

  const sync = run.calls.find((c) => c.args[1] === "sync");
  const derived = sync.args.at(-1);
  assert.notEqual(derived, path.join(lockDir, "requirements-cpu.txt"));
  const text = fs.readFileSync(derived, "utf8");
  const wheel = path.join(baseDir, "downloads", WHEEL_NAME);
  assert.match(text, /^numpy==2\.5\.5 \\$/m, "other packages untouched");
  assert.ok(text.includes(`torch @ file://${wheel} --hash=sha256:${WHEEL_SHA}`), text);
  assert.ok(!text.includes("b".repeat(64)), "torch's other hashes are gone");
  assert.deepEqual(fs.readFileSync(wheel), WHEEL);

  // The bar only goes forward and ends full.
  const fr = seen.map((p) => p.fraction);
  assert.deepEqual(fr, [...fr].sort((a, b) => a - b));
  assert.equal(fr.at(-1), 1);
  assert.equal(seen[0].resumed, false);

  // A successful start's gc clears the downloads with uv's cache.
  rt.gc();
  assert.equal(fs.existsSync(path.join(baseDir, "downloads")), false);
});

test("runtime: a big wheel the app was closed halfway through resumes from its .part", async () => {
  const { lockDir, baseDir } = setup({ cpu: LOCK });
  const fetchImpl = fakeIndex();
  const rt = createRuntime({ statfs: plentyOfSpace, baseDir, flavor: "cpu", lockDir, uv: "uv", run: recordingRun(), fetchImpl, log: () => {} });
  fs.mkdirSync(path.join(baseDir, "downloads"), { recursive: true });
  fs.writeFileSync(path.join(baseDir, "downloads", `${WHEEL_NAME}.part`), WHEEL.subarray(0, 700));
  const seen = [];
  await rt.install({ onProgress: (p) => seen.push(p) });
  const fileReqs = fetchImpl.requests.filter((r) => r.url.startsWith("https://files.example/"));
  // The size probe, then the rest of the file only.
  assert.deepEqual(fileReqs.map((r) => r.range), ["bytes=0-0", "bytes=700-"]);
  assert.deepEqual(fs.readFileSync(path.join(baseDir, "downloads", WHEEL_NAME)), WHEEL);
  assert.equal(seen[0].resumed, true);
});

test("runtime: when the index can't be reached, uv gets the plain lock file", async () => {
  const { lockDir, baseDir } = setup({ cpu: LOCK });
  const run = recordingRun();
  const logs = [];
  const rt = createRuntime({ statfs: plentyOfSpace, baseDir, flavor: "cpu", lockDir, uv: "uv", run, fetchImpl: fakeIndex({ failIndex: true }), log: (m) => logs.push(m) });
  await rt.install();
  const sync = run.calls.find((c) => c.args[1] === "sync");
  assert.equal(sync.args.at(-1), path.join(lockDir, "requirements-cpu.txt"));
  assert.match(logs.join("\n"), /no resumable download for torch/);
});

test("runtime: aborting stops a big download and keeps the .part", async () => {
  const { lockDir, baseDir } = setup({ cpu: LOCK });
  const ac = new AbortController();
  const base = fakeIndex();
  const fetchImpl = async (url, opts) => {
    const res = await base(url, opts);
    if (url.startsWith("https://files.example/") && opts.headers?.Range !== "bytes=0-0") {
      // Hand out half, then the user closes the app.
      const half = Buffer.from(await res.arrayBuffer()).subarray(0, 500);
      const body = new ReadableStream({
        start(c) {
          c.enqueue(half);
          setTimeout(() => ac.abort(), 10);
        },
      });
      return new Response(body, { status: 200 });
    }
    return res;
  };
  const rt = createRuntime({ statfs: plentyOfSpace, baseDir, flavor: "cpu", lockDir, uv: "uv", run: recordingRun(), fetchImpl, log: () => {} });
  await assert.rejects(rt.install({ signal: ac.signal }));
  assert.equal(rt.isReady(), false);
  assert.equal(fs.statSync(path.join(baseDir, "downloads", `${WHEEL_NAME}.part`)).size, 500);
});

test("runtime: watchWritten reads what a process wrote, until it exits", async () => {
  const { EventEmitter } = require("node:events");
  const { watchWritten } = require("../src/runtime");
  const child = Object.assign(new EventEmitter(), { pid: 42 });
  const seen = [];
  let reads = 0;
  const read = (file) => (reads++, assert.equal(file, "/proc/42/io"), `rchar: 9\nwchar: ${reads * 100}\nsyscr: 1\n`);
  watchWritten(child, (n) => seen.push(n), { platform: "linux", pollMs: 1, read });
  while (seen.length < 2) await new Promise((r) => setTimeout(r, 2));
  assert.deepEqual(seen.slice(0, 2), [100, 200]);
  child.emit("close");
  const after = reads;
  await new Promise((r) => setTimeout(r, 15));
  assert.equal(reads, after);
  watchWritten(child, () => {}, { platform: "win32", pollMs: 1, read });
  await new Promise((r) => setTimeout(r, 15));
  assert.equal(reads, after, "nothing to read there");
});

// A finished venv from an earlier lock file, with torch in it.
function finishedVenv(baseDir, key, { torch = "2.14.1+rocm7.2" } = {}) {
  const dir = path.join(baseDir, `venv-${key}`);
  const site = path.join(dir, "lib", "python3.12", "site-packages");
  fs.mkdirSync(path.join(site, `torch-${torch}.dist-info`), { recursive: true });
  fs.mkdirSync(path.join(dir, "bin"));
  fs.writeFileSync(path.join(dir, "bin", "python"), "");
  fs.writeFileSync(path.join(site, "torch.so"), "big");
  fs.writeFileSync(path.join(dir, ".kotoba-ready"), `${key}\n`);
  return dir;
}
const TORCH_LOCK = `torch==2.14.1+rocm7.2 --hash=sha256:${"a".repeat(64)}\npypdfium2==2\n`;

test("runtime: an update that changes packages starts from the venv there is, and leaves that one alone", { skip: process.platform === "win32" }, async () => {
  const { lockDir, baseDir } = setup({ rocm: TORCH_LOCK });
  const old = finishedVenv(baseDir, "rocm-000000000000");
  const asked = [];
  const run = recordingRun();
  const rt = createRuntime({ statfs: plentyOfSpace, baseDir, flavor: "rocm", lockDir, uv: "uv", run, log: () => {}, fetchImpl: async (u) => (asked.push(u), { ok: false }) });
  await rt.install();
  assert.equal(rt.isReady(), true);
  assert.deepEqual(asked, []); // torch is there already
  assert.deepEqual(run.calls.map((c) => c.args.slice(0, 2).join(" ")).slice(0, 2), ["pip sync", "pip install"]); // no new venv
  const so = "lib/python3.12/site-packages/torch.so";
  assert.equal(fs.statSync(path.join(rt.venvDir, so)).ino, fs.statSync(path.join(old, so)).ino);
  assert.equal(fs.readFileSync(path.join(old, ".kotoba-ready"), "utf8"), "rocm-000000000000\n");
  rt.gc();
  assert.deepEqual(fs.readdirSync(baseDir), [path.basename(rt.venvDir)]);
});

test("runtime: the previous venv isn't used when it is of another flavor, unfinished, or shrunk for another GPU", { skip: process.platform === "win32" }, async () => {
  for (const [name, change, gpuTargets, seeded] of /** @type {[string, (dir: string) => void, string[], boolean][]} */ ([
    ["cpu-000000000000", () => {}, [], false],
    ["rocm-000000000000", (d) => fs.rmSync(path.join(d, ".kotoba-ready")), [], false],
    ["rocm-000000000000", (d) => fs.writeFileSync(path.join(d, ".kotoba-gpu-targets"), JSON.stringify({ kept: ["gfx1030"], available: ["gfx1030", "gfx1100"] })), ["gfx1100"], false],
    ["rocm-000000000000", (d) => fs.writeFileSync(path.join(d, ".kotoba-gpu-targets"), JSON.stringify({ kept: ["gfx1100"], available: ["gfx1030", "gfx1100"] })), ["gfx1100"], true],
  ])) {
    const { lockDir, baseDir } = setup({ rocm: TORCH_LOCK });
    change(finishedVenv(baseDir, name));
    const run = recordingRun();
    const rt = createRuntime({ statfs: plentyOfSpace, baseDir, flavor: "rocm", lockDir, uv: "uv", run, log: () => {}, gpuTargets, pruneImpl: () => 0, fetchImpl: async () => ({ ok: false }) });
    await rt.install();
    assert.equal(run.calls[0].args[0] !== "venv", seeded, `${name} ${gpuTargets}`);
  }
});

test("runtime: a venv made from the previous one that doesn't work is built from scratch", { skip: process.platform === "win32" }, async () => {
  const { lockDir, baseDir } = setup({ rocm: TORCH_LOCK });
  finishedVenv(baseDir, "rocm-000000000000");
  const run = recordingRun(({ args, calls }) => args[0] === "-c" && calls.filter((c) => c.args[0] === "-c").length === 1);
  const rt = createRuntime({ statfs: plentyOfSpace, baseDir, flavor: "rocm", lockDir, uv: "uv", run, log: () => {}, fetchImpl: async () => ({ ok: false }) });
  await rt.install();
  assert.equal(rt.isReady(), true);
  assert.equal(run.calls.filter((c) => c.args[0] === "venv").length, 1);
  assert.ok(!fs.existsSync(path.join(rt.venvDir, "lib")));
});

test("runtime: without a connection the copied venv stays, and the next try still only gets what changed", { skip: process.platform === "win32" }, async () => {
  for (const pruned of [false, true]) {
    const { lockDir, baseDir } = setup({ rocm: TORCH_LOCK });
    const old = finishedVenv(baseDir, "rocm-000000000000");
    const gpuTargets = pruned ? ["gfx1100"] : [];
    if (pruned) fs.writeFileSync(path.join(old, ".kotoba-gpu-targets"), JSON.stringify({ kept: gpuTargets, available: gpuTargets }));
    const asked = [];
    let offline = true;
    const record = recordingRun();
    const run = Object.assign(async (cmd, args, opts) => {
      const r = await record(cmd, args, opts);
      return offline && args[1] === "sync" ? { code: 2, out: "error: Request failed after 3 retries\n  Caused by: dns error" } : r;
    }, { calls: record.calls });
    const make = () => createRuntime({ statfs: plentyOfSpace, baseDir, flavor: "rocm", lockDir, uv: "uv", run, log: () => {}, gpuTargets, pruneImpl: () => 0, fetchImpl: async (u) => (asked.push(u), { ok: false }) });
    await assert.rejects(make().install(), /Installing Python packages failed/);
    offline = false;
    await make().install();
    assert.deepEqual(asked, []);
    assert.equal(run.calls.filter((c) => c.args[0] === "venv").length, 0, `pruned: ${pruned}`);
    assert.ok(fs.existsSync(old));
  }
});
