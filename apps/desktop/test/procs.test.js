"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { createProcs, processSpecs, engineSpec, ROCM_ENV } = require("../src/procs");

// Two processes, for what isn't about which ones there are: the first engine
// as src/engines.js starts it, and the api.
const bothSpecs = (o) => [engineSpec({ ...o, sock: o.engineSock }), ...processSpecs(o)];

// A ChildProcess stand-in: stdout/stderr emitters, a pid, and exit() to
// end it. `onSignal` decides what a kill() does to it.
let nextPid = 1000;
function fakeChild() {
  const c = new EventEmitter();
  c.pid = nextPid++;
  c.stdout = new EventEmitter();
  c.stderr = new EventEmitter();
  c.exit = (code, signal = null) => {
    c.emit("exit", code, signal);
    c.emit("close", code, signal);
  };
  return c;
}

function setup({ healthGet = async () => ({ status: 503 }), exitOn = ["SIGTERM"], readCmdline = () => null, isAlive = () => false, specsOf = bothSpecs } = {}) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-procs-test-"));
  const children = [];
  const kills = [];
  const crashes = [];
  const specs = specsOf({
    python: "/rt/venv-cpu-x/bin/python",
    apiSock: path.join(dir, "api.sock"),
    engineSock: path.join(dir, "engine.sock"),
    pythonPath: "/res/python",
    flavor: "cpu",
    dataDir: "/d",
    modelsDir: "/m",
    staticDir: "/res/python/static",
    homeDir: "/home/u",
  });
  const procs = createProcs({
    specs,
    venvDir: "/rt/venv-cpu-x",
    logDir: path.join(dir, "logs"),
    pidFile: path.join(dir, "runtime", "pids.json"),
    spawn: (cmd, args, opts) => {
      const c = fakeChild();
      children.push({ child: c, cmd, args, opts });
      return c;
    },
    kill: (pid, sig) => {
      kills.push([pid, sig]);
      const hit = children.find((c) => c.child.pid === -pid);
      if (hit && exitOn.includes(sig)) setImmediate(() => hit.child.exit(null, sig));
    },
    readCmdline,
    isAlive,
    apiSock: path.join(dir, "api.sock"),
    engineSock: path.join(dir, "engine.sock"),
    healthGet,
    onCrash: (name, code) => crashes.push([name, code]),
  });
  return { dir, procs, children, kills, crashes, pidFile: path.join(dir, "runtime", "pids.json") };
}

test("procs: specs -- both on unix sockets, api pointed at the engine, both on the bundled source", () => {
  const [engine, api] = bothSpecs({
    python: "/py",
    apiSock: "/r/api.sock",
    engineSock: "/r/engine.sock",
    pythonPath: "/src",
    flavor: "cpu",
    dataDir: "/d",
    modelsDir: "/m",
    staticDir: "/s",
    homeDir: "/home/u",
    baseEnv: { HF_TOKEN: "t", PATH: "/usr/bin" },
  });
  assert.deepEqual(engine.args, ["-m", "common.run"]);
  assert.equal(engine.env.ENGINE_MODULE, "engine_kokoro.engine");
  assert.equal(engine.env.ENGINE_UDS, "/r/engine.sock");
  assert.equal(engine.env.ENGINE_ALLOWED_HOSTS, "kotoba");
  assert.equal(engine.env.ENGINE_PORT, undefined);
  assert.equal(engine.env.ENGINE_HOST, undefined);
  assert.equal(engine.env.ENGINE_DEVICE, "cpu");
  assert.equal(engine.env.HF_TOKEN, "t");
  assert.deepEqual(api.args, ["-m", "app.serve", "--uds", "/r/api.sock"]);
  assert.equal(api.env.KOTOBA_ALLOWED_HOSTS, "kotoba");
  assert.equal(api.env.ENGINE_UDS, "/r/engine.sock");
  assert.equal(api.env.ENGINE_URL_KOKORO, "http://kotoba");
  assert.equal(api.env.HOST_HOME, "/home/u");
  assert.equal(api.env.NLTK_DATA, "/m/nltk_data");
  assert.equal(api.env.HF_HUB_OFFLINE, "1");
  for (const s of [engine, api]) {
    assert.equal(s.cmd, "/py");
    assert.equal(s.env.PYTHONPATH, "/src");
    assert.equal(s.env.HF_HOME, "/m/hf");
    assert.equal(s.env.PATH, "/usr/bin");
  }
});

test("procs: rocm flavor gives the engine the GPU env, the api doesn't need it", () => {
  const [engine, api] = bothSpecs({ python: "/py", apiSock: "/a", engineSock: "/e", pythonPath: "/s", flavor: "rocm", dataDir: "/d", modelsDir: "/m", staticDir: "/s", homeDir: "/h" });
  for (const [k, v] of Object.entries(ROCM_ENV)) assert.equal(engine.env[k], v);
  assert.equal(engine.env.ENGINE_DEVICE, "cuda");
  assert.equal(api.env.MIOPEN_FIND_MODE, undefined);
});

test("procs: cuda flavor puts the engine on the GPU without the ROCm tuning", () => {
  const [engine] = bothSpecs({ python: "/py", apiSock: "/a", engineSock: "/e", pythonPath: "/s", flavor: "cuda", dataDir: "/d", modelsDir: "/m", staticDir: "/s", homeDir: "/h" });
  assert.equal(engine.env.ENGINE_DEVICE, "cuda");
  assert.equal(engine.env.MIOPEN_FIND_MODE, undefined);
});

test("procs: cpu flavor runs the engine on the CPU", () => {
  const [engine] = bothSpecs({ python: "/py", apiSock: "/a", engineSock: "/e", pythonPath: "/s", flavor: "cpu", dataDir: "/d", modelsDir: "/m", staticDir: "/s", homeDir: "/h" });
  assert.equal(engine.env.ENGINE_DEVICE, "cpu");
});

test("procs: up spawns both detached, records pids; down SIGTERMs the groups and clears the pid file", async () => {
  const { procs, children, kills, pidFile, crashes } = setup();
  procs.up();
  assert.equal(children.length, 2);
  for (const c of children) assert.equal(c.opts.detached, true);
  const pids = JSON.parse(fs.readFileSync(pidFile, "utf8"));
  assert.deepEqual(Object.keys(pids).sort(), ["api", "engine"]);
  await procs.down(1000);
  assert.deepEqual(kills.map(([, s]) => s), ["SIGTERM", "SIGTERM"]);
  assert.ok(kills.every(([pid]) => pid < 0), "signals go to the process group");
  assert.equal(fs.existsSync(pidFile), false);
  assert.deepEqual(crashes, [], "a requested stop isn't a crash");
});

test("procs: down escalates to SIGKILL when SIGTERM is ignored", async () => {
  const { procs, kills } = setup({ exitOn: ["SIGKILL"] });
  procs.up();
  await procs.down(20);
  assert.deepEqual(kills.map(([, s]) => s), ["SIGTERM", "SIGTERM", "SIGKILL", "SIGKILL"]);
});

test("procs: an unexpected exit is reported as a crash, with its output in logs()", async () => {
  const { procs, children, crashes } = setup();
  procs.up();
  const engine = children[0].child;
  engine.stderr.emit("data", Buffer.from("loading\nTraceback: boom\n"));
  engine.exit(1);
  await new Promise((r) => setImmediate(r));
  assert.deepEqual(crashes, [["engine", 1]]);
  assert.match(procs.logs(), /--- engine ---\nloading\nTraceback: boom/);
});

test("procs: killStale kills only recorded pids still running our venv's python", async () => {
  const { procs, kills, pidFile } = setup({
    readCmdline: (pid) => (pid === 11 ? "/rt/venv-cpu-x/bin/python -m common.run" : pid === 12 ? "/usr/bin/vim" : null),
  });
  fs.mkdirSync(path.dirname(pidFile), { recursive: true });
  fs.writeFileSync(pidFile, JSON.stringify({ engine: 11, api: 12, gone: 13 }));
  assert.equal(await procs.killStale(), 1);
  assert.deepEqual(kills, [[-11, "SIGKILL"]]);
  assert.equal(fs.existsSync(pidFile), false);
});

test("procs: killStale waits until a killed process has really exited, not just lost its cmdline", async () => {
  let aliveChecks = 0;
  const { procs, pidFile } = setup({
    readCmdline: () => "/rt/venv-cpu-x/bin/python -m common.run",
    isAlive: () => ++aliveChecks < 3,
  });
  fs.mkdirSync(path.dirname(pidFile), { recursive: true });
  fs.writeFileSync(pidFile, JSON.stringify({ engine: 11 }));
  assert.equal(await procs.killStale(1000, 1), 1);
  assert.equal(aliveChecks, 3, "polled until the process was gone, then stopped");
});

test("procs: killStale with no pid file is a no-op", async () => {
  const { procs, kills } = setup();
  assert.equal(await procs.killStale(), 0);
  assert.deepEqual(kills, []);
});

test("procs: up removes stale socket files; down removes them again", async () => {
  const { procs, dir } = setup();
  for (const n of ["api.sock", "engine.sock"]) fs.writeFileSync(path.join(dir, n), "");
  procs.up();
  assert.equal(fs.existsSync(path.join(dir, "api.sock")), false);
  assert.equal(fs.existsSync(path.join(dir, "engine.sock")), false);
  fs.writeFileSync(path.join(dir, "api.sock"), "");
  await procs.down(1000);
  assert.equal(fs.existsSync(path.join(dir, "api.sock")), false);
});

test("procs: waitHealthy polls the api socket until it answers 200", async () => {
  let calls = 0;
  const socks = [];
  const { procs } = setup({ healthGet: async (sock) => (socks.push(sock), ++calls < 3 ? Promise.reject(new Error("ENOENT")) : { status: 200 }) });
  procs.up();
  assert.equal(await procs.waitHealthy(5000, 1), true);
  assert.equal(calls, 3);
  assert.ok(socks.every((s) => s.endsWith("api.sock")));
});

test("procs: logs are written to <logDir>/<name>.log", async () => {
  const { procs, children, dir } = setup();
  procs.up();
  children[1].child.stdout.emit("data", Buffer.from("Uvicorn running\n"));
  await procs.down(1000);
  await new Promise((r) => setTimeout(r, 20));
  assert.match(fs.readFileSync(path.join(dir, "logs", "api.log"), "utf8"), /Uvicorn running/);
});

test("procs: a log past its size limit starts again, the output before it in <name>.log.1 (#244)", async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-procs-test-"));
  const children = [];
  const specs = bothSpecs({
    python: "/py", apiSock: path.join(dir, "api.sock"), engineSock: path.join(dir, "engine.sock"),
    pythonPath: "/s", flavor: "cpu", dataDir: "/d", modelsDir: "/m", staticDir: "/s", homeDir: "/h",
  });
  const procs = createProcs({
    specs, venvDir: "/v", logDir: path.join(dir, "logs"), pidFile: path.join(dir, "pids.json"),
    spawn: () => {
      const c = fakeChild();
      children.push(c);
      return c;
    },
    kill: (pid) => {
      const hit = children.find((c) => c.pid === -pid);
      if (hit) setImmediate(() => hit.exit(null, "SIGTERM"));
    },
    apiSock: path.join(dir, "api.sock"), engineSock: path.join(dir, "engine.sock"),
    healthGet: async () => ({ status: 503 }),
    logMaxBytes: 1000,
  });
  procs.up();
  const line = "Traceback: attempt to write a readonly database\n"; // 48 bytes
  for (let i = 0; i < 100; i++) children[1].stderr.emit("data", Buffer.from(`${i} ${line}`));
  children[1].stdout.emit("data", Buffer.from("the last line\n"));
  await procs.down(1000);
  await new Promise((r) => setTimeout(r, 20));
  const log = fs.readFileSync(path.join(dir, "logs", "api.log"), "utf8");
  const older = fs.readFileSync(path.join(dir, "logs", "api.log.1"), "utf8");
  assert.ok(Buffer.byteLength(log) <= 1000, `api.log is ${Buffer.byteLength(log)} bytes`);
  assert.ok(Buffer.byteLength(older) <= 1000, `api.log.1 is ${Buffer.byteLength(older)} bytes`);
  assert.match(log, /the last line/);
  assert.match(log, /output before this is in api\.log\.1/);
  assert.match(older, /Traceback/);
});

test("procs: reload adds --reload and a --reload-dir per dir to the api only", () => {
  const base = { python: "/py", apiSock: "/r/api.sock", engineSock: "/r/engine.sock", pythonPath: "/s", flavor: "cpu", dataDir: "/d", modelsDir: "/m", staticDir: "/s", homeDir: "/h" };
  const [engine, api] = bothSpecs({ ...base, reload: { apiDirs: ["/repo/apps/api/app", "/repo/packages/textpipe/textpipe"] } });
  assert.deepEqual(api.args, ["-m", "uvicorn", "app.main:app", "--uds", "/r/api.sock", "--reload", "--reload-dir", "/repo/apps/api/app", "--reload-dir", "/repo/packages/textpipe/textpipe", "--timeout-graceful-shutdown", "1"]);
  assert.deepEqual(engine.args, ["-m", "common.run"]);
  const [, plain] = bothSpecs(base);
  assert.deepEqual(plain.args, ["-m", "app.serve", "--uds", "/r/api.sock"]);
});

test("procs: output arriving after exit (before close) is logged, not a write-after-end", async () => {
  const { procs, children, crashes } = setup();
  procs.up();
  const engine = children[0].child;
  engine.emit("exit", 1, null);
  engine.stderr.emit("data", Buffer.from("Traceback: late\n"));
  engine.emit("close", 1, null);
  await new Promise((r) => setImmediate(r));
  assert.deepEqual(crashes, [["engine", 1]]);
  assert.match(procs.logs(), /Traceback: late/);
});

test("procs: stdout and stderr keep separate partial lines", async () => {
  const { procs, children } = setup();
  procs.up();
  const engine = children[0].child;
  engine.stdout.emit("data", Buffer.from("out-a"));
  engine.stderr.emit("data", Buffer.from("err-a\n"));
  engine.stdout.emit("data", Buffer.from("-b\n"));
  engine.exit(0);
  await new Promise((r) => setImmediate(r));
  const logs = procs.logs();
  assert.match(logs, /err-a/);
  assert.match(logs, /out-a-b/);
});

test("procs: down gives up waiting after SIGKILL when a process never exits", async () => {
  const { procs, kills } = setup({ exitOn: [] });
  procs.up();
  await procs.down(10, 20);
  assert.deepEqual(kills.map(([, s]) => s), ["SIGTERM", "SIGTERM", "SIGKILL", "SIGKILL"]);
});

test("procs: only the api starts before the window; it knows where the engine will be", () => {
  const base = { python: "/py", apiSock: "/r/api.sock", engineSock: "/r/engine.sock", pythonPath: "/s", flavor: "rocm", dataDir: "/d", modelsDir: "/m", staticDir: "/s", homeDir: "/h", token: "tok" };
  const specs = processSpecs(base);
  assert.deepEqual(specs.map((s) => s.name), ["api"]);
  assert.equal(specs[0].env.ENGINE_UDS_KOKORO, "/r/engine.sock");
  assert.equal(specs[0].env.ENGINE_TOKEN, "tok");
  assert.equal(specs[0].env.KOTOBA_ENGINE_STARTS_LATER, "1");
  // Windows: the api has to know the engine's port.
  const win = processSpecs({ ...base, apiSock: { host: "127.0.0.1", port: 0 }, engineSock: { host: "127.0.0.1", port: 0 } });
  assert.deepEqual(win.map((s) => s.name), ["engine", "api"]);
  assert.equal(win[1].env.KOTOBA_ENGINE_STARTS_LATER, undefined);
});

test("procs: on a graphics card Kokoro's first process starts on the CPU, the extra ones don't", () => {
  const o = { python: "/py", sock: "/e", pythonPath: "/s", dataDir: "/d", modelsDir: "/m", homeDir: "/h" };
  assert.equal(engineSpec({ ...o, flavor: "rocm" }).env.KOTOBA_CPU_FIRST, "1");
  assert.equal(engineSpec({ ...o, flavor: "rocm", name: "engine-2" }).env.KOTOBA_CPU_FIRST, undefined);
  assert.equal(engineSpec({ ...o, flavor: "cpu" }).env.KOTOBA_CPU_FIRST, undefined);
});

test("procs: an engine that stops doesn't keep the window from opening, the api does", async () => {
  const { procs, children, dir } = setup({ healthGet: async () => ({ status: 200 }), specsOf: processSpecs });
  procs.up();
  assert.equal(await procs.waitHealthy(5000, 1), true, "without any engine");
  procs.startExtra(engineSpec({ python: "/py", sock: path.join(dir, "engine.sock"), pythonPath: "/s", flavor: "cpu", dataDir: "/d", modelsDir: "/m", homeDir: "/h" }));
  children[1].child.exit(1);
  await new Promise((r) => setImmediate(r));
  assert.equal(await procs.waitHealthy(5000, 1), true);
  children[0].child.exit(1);
  await new Promise((r) => setImmediate(r));
  assert.equal(await procs.waitHealthy(5000, 1), false, "no waiting out the timeout once it is gone");
});

test("procs: engineSpec builds engine-K on its own socket with the GPU env", () => {
  const spec = engineSpec({ python: "/py", sock: "/r/engine-3.sock", name: "engine-3", pythonPath: "/s", flavor: "rocm", dataDir: "/d", modelsDir: "/m", homeDir: "/h", token: "tok" });
  assert.equal(spec.name, "engine-3");
  assert.equal(spec.env.ENGINE_UDS, "/r/engine-3.sock");
  assert.equal(spec.env.ENGINE_DEVICE, "cuda");
  assert.equal(spec.env.ENGINE_TOKEN, "tok");
});

test("procs: extra engines -- startExtra/stopExtra on demand, no crash screen, down stops all", async () => {
  const { procs, children, kills, crashes, pidFile } = setup();
  const extraExits = [];
  procs.up();
  const sockDir = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-procs-sock-"));
  const sock = path.join(sockDir, "engine-2.sock");
  const spec = engineSpec({ python: "/py", sock, name: "engine-2", pythonPath: "/s", flavor: "cpu", dataDir: "/d", modelsDir: "/m", homeDir: "/h" });
  procs.startExtra(spec);
  fs.writeFileSync(sock, ""); // what the engine's uvicorn would create
  assert.equal(children.length, 3);
  assert.equal(procs.isRunning("engine-2"), true);
  assert.deepEqual(Object.keys(JSON.parse(fs.readFileSync(pidFile, "utf8"))).sort(), ["api", "engine", "engine-2"]);
  await procs.stopExtra("engine-2", 1000);
  assert.equal(procs.isRunning("engine-2"), false);
  assert.deepEqual(kills.map(([, sig]) => sig), ["SIGTERM"]);
  assert.deepEqual(crashes, [], "a deliberate stop of an extra engine isn't a crash");
  assert.equal(fs.existsSync(sock), false, "a stopped extra engine leaves no socket file behind");
  // a second one, stopped by down()
  procs.startExtra({ ...spec, name: "engine-3" });
  await procs.down(1000);
  assert.equal(procs.isRunning("engine-3"), false);
  assert.throws(() => procs.startExtra({ ...spec, name: "engine-4" }), /stopping/, "no spawning once stopping");
  void extraExits;
});

test("procs: an extra engine dying on its own is reported through onExtraExit, not onCrash", async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-procs-test-"));
  const children = [];
  const exits = [];
  const crashes = [];
  const procs = createProcs({
    specs: [],
    venvDir: "/v",
    logDir: path.join(dir, "logs"),
    pidFile: path.join(dir, "pids.json"),
    spawn: () => {
      const c = fakeChild();
      children.push(c);
      return c;
    },
    apiSock: "/x",
    engineSock: "/y",
    onCrash: (n) => crashes.push(n),
    onExtraExit: (n, code) => exits.push([n, code]),
  });
  fs.mkdirSync(path.join(dir, "logs"), { recursive: true });
  procs.startExtra(engineSpec({ python: "/py", sock: path.join(dir, "e2.sock"), name: "engine-2", pythonPath: "/s", flavor: "cpu", dataDir: "/d", modelsDir: "/m", homeDir: "/h" }));
  children[0].exit(1);
  await new Promise((r) => setImmediate(r));
  assert.deepEqual(exits, [["engine-2", 1]]);
  assert.deepEqual(crashes, []);
});

test("procs: waitEngineHealthy -- true once /health answers, false when the process died", async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-procs-test-"));
  const children = [];
  let calls = 0;
  const procs = createProcs({
    specs: [],
    venvDir: "/v",
    logDir: path.join(dir, "logs"),
    pidFile: path.join(dir, "pids.json"),
    spawn: () => {
      const c = fakeChild();
      children.push(c);
      return c;
    },
    apiSock: "/x",
    engineSock: "/y",
    engineHealthGet: async () => ({ status: ++calls < 3 ? 503 : 200 }),
  });
  fs.mkdirSync(path.join(dir, "logs"), { recursive: true });
  const spec = engineSpec({ python: "/py", sock: path.join(dir, "e2.sock"), name: "engine-2", pythonPath: "/s", flavor: "cpu", dataDir: "/d", modelsDir: "/m", homeDir: "/h" });
  procs.startExtra(spec);
  assert.equal(await procs.waitEngineHealthy("engine-2", "/s", 5000, 1), true);
  children[0].exit(1);
  await new Promise((r) => setImmediate(r));
  assert.equal(await procs.waitEngineHealthy("engine-2", "/s", 5000, 1), false);
});

test("procs: the api gets KOTOBA_LOG_DIR and KOTOBA_APP_VERSION when given", () => {
  const [, api] = bothSpecs({
    python: "/py", apiSock: "/a.sock", engineSock: "/e.sock", pythonPath: "/src", flavor: "cpu",
    dataDir: "/d", modelsDir: "/m", staticDir: "/s", homeDir: "/h", token: "t",
    logDir: "/logs", appVersion: "9.9.9",
  });
  assert.equal(api.env.KOTOBA_LOG_DIR, "/logs");
  assert.equal(api.env.KOTOBA_APP_VERSION, "9.9.9");
});

test("procs: tells the api that the voice comes later, and where its packages will be (ADR 0058)", () => {
  const base = { python: "/py", apiSock: "/r/api.sock", engineSock: "/r/engine.sock", pythonPath: "/s", flavor: "cpu", dataDir: "/d", modelsDir: "/m", staticDir: "/s", homeDir: "/h" };
  const api = (later) => processSpecs({ ...base, later }).find((s) => s.name === "api").env;
  assert.deepEqual([api(null).KOTOBA_SETUP_PENDING, api(null).KOTOBA_LATER_PACKAGES], [undefined, undefined]);
  assert.deepEqual([api({ sitePackages: "/v/lib" }).KOTOBA_SETUP_PENDING, api({ sitePackages: "/v/lib" }).KOTOBA_LATER_PACKAGES], ["1", "/v/lib"]);
  assert.equal(api({ sitePackages: null }).KOTOBA_LATER_PACKAGES, undefined);
});
