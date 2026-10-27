"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { createProcs, processSpecs, ROCM_ENV } = require("../src/procs");

// A ChildProcess stand-in: stdout/stderr emitters, a pid, and exit() to
// end it. `onSignal` decides what a kill() does to it.
let nextPid = 1000;
function fakeChild() {
  const c = new EventEmitter();
  c.pid = nextPid++;
  c.stdout = new EventEmitter();
  c.stderr = new EventEmitter();
  c.exit = (code, signal = null) => c.emit("exit", code, signal);
  return c;
}

function setup({ exitOn = ["SIGTERM"], readCmdline = () => null, isAlive = () => false } = {}) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-procs-test-"));
  const children = [];
  const kills = [];
  const crashes = [];
  const specs = processSpecs({
    python: "/rt/venv-cpu-x/bin/python",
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
    probePort: async (port) => port === 8101,
    onCrash: (name, code) => crashes.push([name, code]),
  });
  return { dir, procs, children, kills, crashes, pidFile: path.join(dir, "runtime", "pids.json") };
}

test("procs: specs -- engine on 127.0.0.1:8101, api pointed at it, both on the bundled source", () => {
  const [engine, api] = processSpecs({
    python: "/py",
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
  assert.equal(engine.env.ENGINE_HOST, "127.0.0.1");
  assert.equal(engine.env.ENGINE_PORT, "8101");
  assert.equal(engine.env.ENGINE_DEVICE, "cpu");
  assert.equal(engine.env.HF_TOKEN, "t");
  assert.ok(api.args.includes("127.0.0.1"));
  assert.equal(api.env.ENGINE_URL_KOKORO, "http://127.0.0.1:8101");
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
  const [engine, api] = processSpecs({ python: "/py", pythonPath: "/s", flavor: "rocm", dataDir: "/d", modelsDir: "/m", staticDir: "/s", homeDir: "/h" });
  for (const [k, v] of Object.entries(ROCM_ENV)) assert.equal(engine.env[k], v);
  assert.equal(engine.env.ENGINE_DEVICE, "cuda");
  assert.equal(api.env.MIOPEN_FIND_MODE, undefined);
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
  assert.equal(await procs.waitHealthy(5000), false, "no waiting out the timeout once a process died");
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

test("procs: portsInUse lists every busy port", async () => {
  const { procs } = setup();
  assert.deepEqual(await procs.portsInUse(), [8101]);
});

test("procs: logs are written to <logDir>/<name>.log", async () => {
  const { procs, children, dir } = setup();
  procs.up();
  children[1].child.stdout.emit("data", Buffer.from("Uvicorn running\n"));
  await procs.down(1000);
  await new Promise((r) => setTimeout(r, 20));
  assert.match(fs.readFileSync(path.join(dir, "logs", "api.log"), "utf8"), /Uvicorn running/);
});
