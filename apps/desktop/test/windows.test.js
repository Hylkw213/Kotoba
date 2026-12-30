// The Windows code paths (ADR 0037), exercised on Linux with `platform`
// injected: loopback endpoints instead of unix sockets, the Windows data
// dirs and venv layout, PATHEXT lookup, winget hints, taskkill.
"use strict";
// A disk with room for any runtime, so these tests don't depend on the machine's free space (#253).
const plentyOfSpace = () => ({ bavail: 1e6, bsize: 1e6 });
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");

const endpoint = require("../src/endpoint");
const pathsMod = require("../src/paths");
const runtimeMod = require("../src/runtime");
const runMod = require("../src/run");
const hostdeps = require("../src/hostdeps");
const gpu = require("../src/gpu");
const { createProcs, processSpecs } = require("../src/procs");
const { getOverSocket } = require("../src/scheme");

const tmp = () => fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-win-test-"));

test("endpoint: socket paths, loopback ports and getters become http options", () => {
  assert.deepEqual(endpoint.connectOpts("/r/api.sock"), { socketPath: "/r/api.sock" });
  assert.deepEqual(endpoint.connectOpts({ host: "127.0.0.1", port: 5000 }), { host: "127.0.0.1", port: 5000 });
  assert.deepEqual(endpoint.connectOpts(() => ({ port: 5001 })), { host: "127.0.0.1", port: 5001 });
  assert.throws(() => endpoint.connectOpts(null));
  assert.equal(endpoint.isTcp("/r/api.sock"), false);
  assert.equal(endpoint.isTcp({ port: 1 }), true);
  assert.equal(endpoint.tcpUrl({ host: "127.0.0.1", port: 8123 }), "http://127.0.0.1:8123");
});

test("endpoint: freePort returns a bindable loopback port", async () => {
  const port = await endpoint.freePort();
  assert.ok(Number.isInteger(port) && port > 0);
  const srv = http.createServer((_q, r) => r.end("ok"));
  await new Promise((res) => srv.listen(port, "127.0.0.1", res));
  srv.close();
});

test("scheme: getOverSocket reaches a TCP endpoint with Host: kotoba", async () => {
  let seenHost = null;
  const srv = http.createServer((req, res) => {
    seenHost = req.headers.host;
    res.end("{}");
  });
  await new Promise((res) => srv.listen(0, "127.0.0.1", res));
  try {
    const r = await getOverSocket({ host: "127.0.0.1", port: srv.address().port }, "/api/health");
    assert.equal(r.status, 200);
    assert.equal(seenHost, "kotoba");
  } finally {
    srv.close();
  }
});

test("paths: Windows keeps everything under %LOCALAPPDATA%\\Kotoba, with no sockets", () => {
  const local = tmp();
  const env = { LOCALAPPDATA: local };
  const p = pathsMod.resolvePaths({ env, homeDir: "/home/u", resourcesDir: "/res", platform: "win32" });
  const base = path.join(local, "Kotoba");
  assert.equal(pathsMod.baseDir({ env, homeDir: "/home/u", platform: "win32" }), base);
  assert.equal(p.dataDir, path.join(base, "data"));
  assert.equal(p.logDir, path.join(base, "logs"));
  assert.equal(p.socketDir, path.join(base, "run"));
  assert.ok(fs.statSync(p.socketDir).isDirectory());
  assert.equal(p.apiSock, null);
  assert.deepEqual(p.engineSocks, {});
  assert.equal(p.uv, path.join("/res", "bin", "uv.exe"));
  assert.equal(pathsMod.coverCacheDir({ env, homeDir: "/home/u", platform: "win32" }), path.join(base, "cache", "covers"));
  // No LOCALAPPDATA: the usual place under the profile.
  assert.equal(pathsMod.baseDir({ env: {}, homeDir: "/home/u", platform: "win32" }), path.join("/home/u", "AppData", "Local", "Kotoba"));
});

test("runtime: Windows uses its own lock file and Scripts\\python.exe", () => {
  assert.equal(runtimeMod.lockFileName("cpu", "win32"), "requirements-cpu-windows.txt");
  assert.equal(runtimeMod.lockFileName("cpu", "linux"), "requirements-cpu.txt");
  assert.equal(runtimeMod.venvPython("/v", "win32"), path.join("/v", "Scripts", "python.exe"));
  const lockDir = tmp();
  fs.writeFileSync(path.join(lockDir, "requirements-cpu-windows.txt"), "torch==2.14.1+cpu\n");
  fs.writeFileSync(path.join(lockDir, "requirements-cpu-models.txt"), "torch==2.9.1+cpu\n");
  const rt = runtimeMod.createRuntime({ statfs: plentyOfSpace, baseDir: "/rt", flavor: "cpu", lockDir, uv: "uv.exe", run: async () => ({ code: 0, out: "" }), platform: "win32" });
  assert.equal(rt.python, path.join(rt.venvDir, "Scripts", "python.exe"));
});

test("runtime: the committed Windows lock file exists, without PyTorch", () => {
  const text = fs.readFileSync(path.join(__dirname, "..", "runtime", "requirements-cpu-windows.txt"), "utf8");
  assert.match(text, /^onnxruntime==/m);
  assert.doesNotMatch(text, /^(torch|transformers|kokoro)==/m);
  assert.doesNotMatch(text, /^uvloop==/m);
});

// A fake uv: `venv` writes pyvenv.cfg pointing at `home`; the rest succeed.
function fakeUv(home, calls) {
  return async (cmd, args) => {
    calls.push([cmd, ...args]);
    if (args[0] === "venv") {
      const venv = args[args.length - 1];
      fs.mkdirSync(venv, { recursive: true });
      fs.writeFileSync(path.join(venv, "pyvenv.cfg"), `home = ${home}\nimplementation = CPython\n`);
    }
    return { code: 0, out: "" };
  };
}

test("runtime: Windows install copies the bundled C++ runtime next to the real python.exe", async () => {
  const lockDir = tmp();
  fs.writeFileSync(path.join(lockDir, "requirements-cpu-windows.txt"), "torch==2.9.1+cpu\n");
  fs.writeFileSync(path.join(lockDir, "requirements-cpu-models.txt"), "torch==2.9.1+cpu\n");
  const home = tmp();
  fs.writeFileSync(path.join(home, "vcruntime140.dll"), "old");
  const vc = tmp();
  for (const n of ["msvcp140.dll", "vcomp140.dll", "vcruntime140.dll"]) fs.writeFileSync(path.join(vc, n), `new ${n}`);
  fs.writeFileSync(path.join(vc, "README.txt"), "not a dll");
  const calls = [];
  const rt = runtimeMod.createRuntime({ statfs: plentyOfSpace, baseDir: tmp(), flavor: "cpu", lockDir, uv: "uv.exe", run: fakeUv(home, calls), platform: "win32", vcRuntimeDir: vc });
  await rt.install(() => {});
  assert.deepEqual(fs.readdirSync(home).sort(), ["msvcp140.dll", "vcomp140.dll", "vcruntime140.dll"]);
  assert.equal(fs.readFileSync(path.join(home, "vcruntime140.dll"), "utf8"), "new vcruntime140.dll");
  // The copy happens after `uv venv` and before anything is imported.
  assert.equal(calls[0][1], "venv");
  assert.ok(rt.isReady());
});

test("runtime: Windows ends what an older version left running before it replaces files, and leaves identical DLLs alone", async () => {
  const lockDir = tmp();
  fs.writeFileSync(path.join(lockDir, "requirements-cpu-windows.txt"), "onnxruntime==1\n");
  fs.writeFileSync(path.join(lockDir, "requirements-cpu-models.txt"), "torch==2.9.1+cpu\n");
  const [home, vc, baseDir] = [tmp(), tmp(), tmp()];
  fs.writeFileSync(path.join(vc, "msvcp140.dll"), "same");
  fs.writeFileSync(path.join(home, "msvcp140.dll"), "same");
  fs.chmodSync(path.join(home, "msvcp140.dll"), 0o444); // writing it would fail, as with a DLL in use
  const order = [];
  const uv = fakeUv(home, []);
  const rt = runtimeMod.createRuntime({ statfs: plentyOfSpace, statfs: plentyOfSpace,
    baseDir, flavor: "cpu", lockDir, uv: "uv.exe", platform: "win32", vcRuntimeDir: vc, log: () => {},
    stopLeftovers: (dir) => (order.push(`stop ${dir}`), [688]),
    run: (...a) => (order.push(a[1][0]), uv(...a)),
  });
  await rt.install();
  assert.deepEqual(order.slice(0, 2), [`stop ${baseDir}`, "venv"]);
  assert.ok(rt.isReady());
});

test("runtime: winStopLeftovers looks only inside the runtime folder", () => {
  let seen;
  const pids = runtimeMod.winStopLeftovers("C:\\K\\runtime", (cmd, args, opts) => {
    seen = { cmd, script: args.at(-1), dir: opts.env.KOTOBA_LEFTOVERS_IN };
    return { status: 0, stdout: "688\r\n5528\r\n" };
  });
  assert.deepEqual(pids, [688, 5528]);
  assert.equal(seen.cmd, "powershell.exe");
  assert.equal(seen.dir, "C:\\K\\runtime\\");
  assert.match(seen.script, /ExecutablePath\.StartsWith/);
});

test("runtime: without a bundled C++ runtime (dev mode, Linux) nothing is copied", async () => {
  const lockDir = tmp();
  fs.writeFileSync(path.join(lockDir, "requirements-cpu.txt"), "torch==2.9.1+cpu\n");
  fs.writeFileSync(path.join(lockDir, "requirements-cpu-models.txt"), "torch==2.9.1+cpu\n");
  const home = tmp();
  const rt = runtimeMod.createRuntime({ statfs: plentyOfSpace, baseDir: tmp(), flavor: "cpu", lockDir, uv: "uv", run: fakeUv(home, []), platform: "linux", vcRuntimeDir: null });
  await rt.install(() => {});
  assert.deepEqual(fs.readdirSync(home), []);
});

test("runtime: venvHome reads pyvenv.cfg's home", () => {
  const v = tmp();
  fs.writeFileSync(path.join(v, "pyvenv.cfg"), "home = C:\\Users\\u\\AppData\\Local\\Kotoba\\runtime\\python\\cpython-3.12\r\nversion_info = 3.12.14\r\n");
  assert.equal(runtimeMod.venvHome(v), "C:\\Users\\u\\AppData\\Local\\Kotoba\\runtime\\python\\cpython-3.12");
  fs.writeFileSync(path.join(v, "pyvenv.cfg"), "version = 3.12\n");
  assert.throws(() => runtimeMod.venvHome(v), /no home/);
});

test("run.which: Windows tries each PATHEXT extension on a ;-separated PATH", async () => {
  const a = tmp();
  const b = tmp();
  fs.writeFileSync(path.join(b, "ffmpeg.EXE"), "");
  assert.equal(await runMod.which("ffmpeg", `${a};${b}`, { platform: "win32", pathExt: ".COM;.EXE" }), path.join(b, "ffmpeg.EXE"));
  assert.equal(await runMod.which("espeak-ng", `${a};${b}`, { platform: "win32", pathExt: ".EXE" }), null);
});

test("hostdeps: Windows PATH gains the winget install dirs; elsewhere it's untouched", () => {
  const env = { Path: "C:\\Windows", ProgramFiles: "C:\\Program Files", LOCALAPPDATA: "C:\\Users\\u\\AppData\\Local" };
  const p = hostdeps.hostPath(env, "win32").split(";");
  assert.equal(p[0], "C:\\Windows");
  assert.ok(p.includes("C:\\Program Files\\eSpeak NG"));
  assert.ok(p.includes("C:\\Program Files\\Tesseract-OCR"));
  assert.ok(p.includes("C:\\Users\\u\\AppData\\Local\\Microsoft\\WinGet\\Links"));
  assert.equal(hostdeps.hostPath({ PATH: "/usr/bin" }, "linux"), "/usr/bin");
});

test("hostdeps: one winget command names each missing program once, from the winget source", () => {
  const cmd = "winget install -e --source winget --accept-package-agreements --accept-source-agreements";
  assert.equal(hostdeps.windowsInstallCommand(["ffmpeg"]), `${cmd} Gyan.FFmpeg`);
  const both = hostdeps.windowsInstallCommand(["espeak-ng", "tesseract", "tesseract-eng"]);
  assert.equal(both, `${cmd} eSpeak-NG.eSpeak-NG UB-Mannheim.TesseractOCR`);
  // No ";" (PowerShell only): the line must also work pasted into cmd.exe.
  assert.ok(!both.includes(";"));
});

test("hostdeps: the tesseract language check runs the binary which() found", async () => {
  const ran = [];
  const out = await hostdeps.missing({
    which: async (n) => `C:\\Program Files\\Tesseract-OCR\\${n}.exe`,
    run: async (cmd, args) => {
      ran.push(cmd);
      return { code: 0, out: "List of available languages:\neng\nosd\n" };
    },
  });
  assert.deepEqual(out, []);
  assert.deepEqual(ran, ["C:\\Program Files\\Tesseract-OCR\\tesseract.exe"]);
});

test("hostdeps: the bundled tools -- dirs, data env vars, and null without them", () => {
  const res = "C:\\Users\\u\\AppData\\Local\\Programs\\Kotoba\\resources\\resources";
  const seen = [];
  const tools = hostdeps.bundledTools(res, { platform: "win32", exists: (p) => (seen.push(p), true) });
  assert.deepEqual(seen, [`${res}\\tools\\ffmpeg\\ffmpeg.exe`, `${res}\\tools\\vcruntime\\msvcp140.dll`]);
  assert.equal(tools.vcRuntime, `${res}\\tools\\vcruntime`);
  assert.deepEqual(tools.dirs, [`${res}\\tools\\ffmpeg`, `${res}\\tools\\espeak-ng`, `${res}\\tools\\tesseract`]);
  assert.deepEqual(tools.env, {
    ESPEAK_DATA_PATH: `${res}\\tools\\espeak-ng`, // the folder holding espeak-ng-data
    TESSDATA_PREFIX: `${res}\\tools\\tesseract\\tessdata`, // tessdata itself
  });
  // An older build without the C++ runtime: the tools, no vcRuntime.
  const noVc = hostdeps.bundledTools(res, { platform: "win32", exists: (p) => !p.endsWith("msvcp140.dll") });
  assert.equal(noVc.vcRuntime, null);
  // A build without them (dev mode), and Linux, fall back to the user's own.
  assert.equal(hostdeps.bundledTools(res, { platform: "win32", exists: () => false }), null);
  assert.equal(hostdeps.bundledTools("/opt/Kotoba/resources/resources", { platform: "linux", exists: () => true }), null);
});

test("hostdeps: bundled tool dirs go first on PATH, before the user's own installs", () => {
  const env = { Path: "C:\\Windows", ProgramFiles: "C:\\Program Files" };
  const p = hostdeps.hostPath(env, "win32", "C:\\ff\\bin", ["C:\\K\\tools\\ffmpeg", "C:\\K\\tools\\tesseract"]).split(";");
  assert.deepEqual(p.slice(0, 4), ["C:\\K\\tools\\ffmpeg", "C:\\K\\tools\\tesseract", "C:\\Windows", "C:\\ff\\bin"]);
  assert.ok(p.includes("C:\\Program Files\\Tesseract-OCR")); // winget fallback still there
  assert.equal(hostdeps.hostPath({ PATH: "/usr/bin" }, "linux", "", ["C:\\K\\tools\\ffmpeg"]), "/usr/bin");
});

test("hostdeps: the tesseract language check gets the bundled TESSDATA_PREFIX", async () => {
  const opts = [];
  await hostdeps.missing({
    which: async (n) => `C:\\K\\tools\\tesseract\\${n}.exe`,
    run: async (_cmd, _args, o) => (opts.push(o), { code: 0, out: "eng\n" }),
    env: { TESSDATA_PREFIX: "C:\\K\\tools\\tesseract\\tessdata" },
  });
  assert.deepEqual(opts, [{ env: { TESSDATA_PREFIX: "C:\\K\\tools\\tesseract\\tessdata" } }]);
});

test("gpu: Windows runs on the CPU", () => {
  assert.deepEqual(gpu.detectHost({ platform: "win32", env: {} }), { flavor: "cpu" });
});

test("procs: TCP endpoints -- uvicorn on a loopback port, the api given the engine's URL", () => {
  const [engine, api] = processSpecs({
    python: "C:\\rt\\Scripts\\python.exe",
    apiSock: { host: "127.0.0.1", port: 50001 },
    engineSock: { host: "127.0.0.1", port: 50002 },
    pythonPath: "/src",
    flavor: "cpu",
    dataDir: "/d",
    modelsDir: "/m",
    staticDir: "/s",
    homeDir: "/h",
    token: "tok",
  });
  assert.equal(engine.env.ENGINE_HOST, "127.0.0.1");
  assert.equal(engine.env.ENGINE_PORT, "50002");
  assert.equal(engine.env.ENGINE_UDS, undefined);
  assert.equal(engine.env.ENGINE_TOKEN, "tok");
  assert.deepEqual(api.args, ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "50001"]);
  assert.equal(api.env.ENGINE_URL_KOKORO, "http://127.0.0.1:50002");
  assert.equal(api.env.ENGINE_UDS, undefined);
  assert.equal(api.env.ENGINE_UDS_KOKORO, undefined);
  assert.equal(api.env.KOTOBA_API_TOKEN, "tok");
});

test("procs: port 0 -- each process binds its own port; the api waits for the engine's", () => {
  const apiSock = { host: "127.0.0.1", port: 0 };
  const engineSock = { host: "127.0.0.1", port: 0 };
  const [engine, api] = processSpecs({ python: "py.exe", apiSock, engineSock, pythonPath: "/src", flavor: "cpu", dataDir: "/d", modelsDir: "/m", staticDir: "/s", homeDir: "/h", token: "tok" });
  assert.equal(engine.env.ENGINE_PORT, "0");
  assert.equal(engine.endpoint, engineSock);
  assert.deepEqual(api.args, ["-m", "app.serve", "--host", "127.0.0.1"]);
  assert.equal(api.endpoint, apiSock);
  assert.equal(api.waitFor, "engine");
  engineSock.port = 51234; // what procs does once the engine reports it
  assert.equal(api.env.ENGINE_URL_KOKORO(), "http://127.0.0.1:51234");
  // uvicorn --reload (dev) can't bind port 0 itself: a fixed port, uvicorn's CLI.
  const [, devApi] = processSpecs({ python: "py.exe", apiSock: { host: "127.0.0.1", port: 50001 }, engineSock: { host: "127.0.0.1", port: 0 }, pythonPath: "/src", flavor: "cpu", dataDir: "/d", modelsDir: "/m", staticDir: "/s", homeDir: "/h", reload: { apiDirs: ["/a"] } });
  assert.deepEqual(devApi.args.slice(0, 7), ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "50001"]);
});

function windowsProcs({ apiSock, engineSock, healthGet = async () => ({ status: 503 }) }) {
  const dir = tmp();
  const children = [];
  const specs = processSpecs({ python: "py.exe", apiSock, engineSock, pythonPath: "/src", flavor: "cpu", dataDir: "/d", modelsDir: "/m", staticDir: "/s", homeDir: "/h", token: "tok" });
  let pid = 5000;
  const procs = createProcs({
    specs,
    platform: "win32",
    venvDir: "C:\\rt\\venv-cpu-x",
    logDir: path.join(dir, "logs"),
    pidFile: path.join(dir, "pids.json"),
    spawn: (cmd, args, opts) => {
      const c = fakeChild(pid++);
      children.push({ child: c, args, opts });
      return c;
    },
    killTree: (p) => {
      const hit = children.find((c) => c.child.pid === p);
      if (hit) setImmediate(() => hit.child.exit(1));
    },
    apiSock,
    engineSock,
    healthGet,
  });
  return { procs, children };
}

test("procs: the api starts once the engine reports its port, with that port as ENGINE_URL", async () => {
  const apiSock = { host: "127.0.0.1", port: 0 };
  const engineSock = { host: "127.0.0.1", port: 0 };
  const { procs, children } = windowsProcs({ apiSock, engineSock });
  const started = procs.up();
  assert.equal(children.length, 1, "only the engine until it has a port");
  // Output before the marker, and the marker split across two chunks.
  children[0].child.stdout.emit("data", Buffer.from("INFO: loading\nKOTOBA_LISTEN"));
  children[0].child.stdout.emit("data", Buffer.from("ING port=50123\r\n"));
  assert.equal(await started, true);
  assert.equal(engineSock.port, 50123);
  assert.equal(children.length, 2);
  assert.equal(children[1].opts.env.ENGINE_URL_KOKORO, "http://127.0.0.1:50123");
  assert.equal(typeof children[1].opts.env.ENGINE_URL_KOKORO, "string");
  children[1].child.stdout.emit("data", Buffer.from("KOTOBA_LISTENING port=50124\n"));
  assert.equal(apiSock.port, 50124);
  assert.equal(await procs.waitPort("api"), 50124);
  // A later look-alike line (e.g. in a log) changes nothing.
  children[1].child.stdout.emit("data", Buffer.from("KOTOBA_LISTENING port=1\n"));
  assert.equal(apiSock.port, 50124);
  await procs.down(1000, 1000);
});

test("procs: an engine that exits without a port means no api, and up() says so", async () => {
  const { procs, children } = windowsProcs({ apiSock: { host: "127.0.0.1", port: 0 }, engineSock: { host: "127.0.0.1", port: 0 } });
  const started = procs.up();
  children[0].child.exit(1);
  assert.equal(await started, false);
  assert.equal(children.length, 1);
  assert.equal(await procs.waitHealthy(50, 10), false);
});

test("procs: an engine that dies after it gave its port, before the window opens, is a failed start", async () => {
  // Nothing starts it again there, and there is no window yet to report a crash in.
  for (const during of [false, true]) {
    let children;
    const healthGet = async () => {
      if (during) children[0].child.exit(1); // while the api answers
      await new Promise((r) => setImmediate(r));
      return { status: 200 };
    };
    const w = windowsProcs({ apiSock: { host: "127.0.0.1", port: 0 }, engineSock: { host: "127.0.0.1", port: 0 }, healthGet });
    children = w.children;
    const started = w.procs.up();
    children[0].child.stdout.emit("data", Buffer.from("KOTOBA_LISTENING port=50123\n"));
    assert.equal(await started, true);
    if (!during) {
      assert.equal(await w.procs.waitHealthy(5000, 1), true, "it is not waited for");
      children[0].child.exit(1);
      await new Promise((r) => setImmediate(r));
    }
    assert.equal(await w.procs.waitHealthy(5000, 1), false);
  }
});

test("procs: down() while waiting for the engine's port starts nothing more", async () => {
  const { procs, children } = windowsProcs({ apiSock: { host: "127.0.0.1", port: 0 }, engineSock: { host: "127.0.0.1", port: 0 } });
  const started = procs.up();
  await procs.down(1000, 1000);
  assert.equal(await started, false);
  assert.equal(children.length, 1);
});

function fakeChild(pid) {
  const c = new EventEmitter();
  c.pid = pid;
  c.stdout = new EventEmitter();
  c.stderr = new EventEmitter();
  c.exit = (code, signal = null) => {
    c.emit("exit", code, signal);
    c.emit("close", code, signal);
  };
  return c;
}

test("procs: Windows spawns undetached with hidden windows and stops trees with taskkill", async () => {
  const dir = tmp();
  const children = [];
  const treeKills = [];
  const specs = processSpecs({
    python: "py.exe",
    apiSock: { host: "127.0.0.1", port: 50001 },
    engineSock: { host: "127.0.0.1", port: 50002 },
    pythonPath: "/src",
    flavor: "cpu",
    dataDir: "/d",
    modelsDir: "/m",
    staticDir: "/s",
    homeDir: "/h",
  });
  let pid = 4000;
  const procs = createProcs({
    specs,
    platform: "win32",
    venvDir: "C:\\rt\\venv-cpu-x",
    logDir: path.join(dir, "logs"),
    pidFile: path.join(dir, "pids.json"),
    spawn: (cmd, args, opts) => {
      const c = fakeChild(pid++);
      children.push({ child: c, opts });
      return c;
    },
    kill: () => assert.fail("no POSIX signals on Windows"),
    killTree: (p) => {
      treeKills.push(p);
      const hit = children.find((c) => c.child.pid === p);
      setImmediate(() => hit.child.exit(1));
    },
    apiSock: { host: "127.0.0.1", port: 50001 },
    engineSock: { host: "127.0.0.1", port: 50002 },
    healthGet: async () => ({ status: 503 }),
  });
  procs.up();
  assert.equal(children.length, 2);
  for (const { opts } of children) {
    assert.equal(opts.detached, false);
    assert.equal(opts.windowsHide, true);
  }
  await procs.down(1000, 1000);
  assert.deepEqual(treeKills.sort(), [4000, 4001]);
});

test("procs: Windows killStale taskkills a recorded pid still running our venv's python", async () => {
  const dir = tmp();
  const pidFile = path.join(dir, "pids.json");
  fs.writeFileSync(pidFile, JSON.stringify({ engine: 77, api: 78 }));
  const treeKills = [];
  const procs = createProcs({
    specs: [],
    platform: "win32",
    venvDir: "C:\\rt\\venv-cpu-x",
    logDir: dir,
    pidFile,
    spawn: () => assert.fail("no spawn"),
    killTree: (p) => treeKills.push(p),
    readCmdline: (p) => (p === 77 ? "C:\\rt\\venv-cpu-x\\Scripts\\python.exe -m common.run" : "C:\\other.exe"),
    isAlive: () => false,
    apiSock: { port: 1 },
    engineSock: { port: 2 },
  });
  assert.equal(await procs.killStale(), 1);
  assert.deepEqual(treeKills, [77]);
  assert.equal(fs.existsSync(pidFile), false);
});

test("hostdeps: registry PATH values are parsed and %VARS% expanded", () => {
  const out = "\r\nHKEY_CURRENT_USER\\Environment\r\n    Path    REG_EXPAND_SZ    %USERPROFILE%\\AppData\\Local\\Microsoft\\WindowsApps;C:\\ff\\bin\r\n\r\n";
  assert.equal(hostdeps.parseRegPath(out, { UserProfile: "C:\\Users\\u" }), "C:\\Users\\u\\AppData\\Local\\Microsoft\\WindowsApps;C:\\ff\\bin");
  assert.equal(hostdeps.parseRegPath("ERROR: not found", {}), "");
  assert.equal(hostdeps.parseRegPath("    Path    REG_SZ    %NOPE%\\x", {}), "%NOPE%\\x");
});

test("hostdeps: registryPath joins machine then user PATH; hostPath puts it before the tool dirs", async () => {
  const calls = [];
  const reg = await hostdeps.registryPath({
    env: {},
    run: async (cmd, args) => {
      calls.push([cmd, args[1]]);
      return args[1].startsWith("HKLM") ? { code: 0, out: "    Path    REG_EXPAND_SZ    C:\\Windows" } : { code: 0, out: "    Path    REG_SZ    C:\\ff\\bin" };
    },
  });
  assert.equal(reg, "C:\\Windows;C:\\ff\\bin");
  assert.deepEqual(calls.map((c) => c[0]), ["reg", "reg"]);
  const p = hostdeps.hostPath({ Path: "C:\\old" }, "win32", reg).split(";");
  assert.deepEqual(p.slice(0, 3), ["C:\\old", "C:\\Windows", "C:\\ff\\bin"]);
});

test("paths: Windows keeps phone keys out of roaming %APPDATA%, moving old ones once", () => {
  const root = tmp();
  const userData = path.join(root, "Roaming", "Kotoba");
  const env = { LOCALAPPDATA: path.join(root, "Local") };
  fs.mkdirSync(path.join(userData, "phone"), { recursive: true });
  fs.writeFileSync(path.join(userData, "phone", "identity.json"), "{}");
  const parent = pathsMod.phoneParentDir({ userDataDir: userData, env, homeDir: root, platform: "win32" });
  assert.equal(parent, path.join(root, "Local", "Kotoba"));
  assert.equal(fs.readFileSync(path.join(parent, "phone", "identity.json"), "utf8"), "{}");
  assert.equal(fs.existsSync(path.join(userData, "phone")), false);
  // Linux: Electron's userData, untouched.
  assert.equal(pathsMod.phoneParentDir({ userDataDir: userData, env, homeDir: root, platform: "linux" }), userData);
});

test("procs: every Python process reads and writes UTF-8, whatever the system's code page", () => {
  const { processSpecs, engineSpec } = require("../src/procs");
  const o = { python: "p", pythonPath: "s", flavor: "cpu", dataDir: "d", modelsDir: "m", homeDir: "h" };
  const specs = [...processSpecs({ ...o, apiSock: "/a", engineSock: "/e", staticDir: "st" }), engineSpec({ ...o, sock: "/e" }), engineSpec({ ...o, sock: "/k", engineId: "kitten" })];
  assert.deepEqual(specs.map((s) => s.env.PYTHONUTF8), ["1", "1", "1"]);
});
