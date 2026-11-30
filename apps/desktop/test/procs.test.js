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
  c.exit = (code, signal = null) => {
    c.emit("exit", code, signal);
    c.emit("close", code, signal);
  };
  return c;
}

function setup({ healthGet = async () => ({ status: 503 }), exitOn = ["SIGTERM"], readCmdline = () => null, isAlive = () => false } = {}) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-procs-test-"));
  const children = [];
  const kills = [];
  const crashes = [];
  const specs = processSpecs({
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
  const [engine, api] = processSpecs({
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
  assert.deepEqual(api.args, ["-m", "uvicorn", "app.main:app", "--uds", "/r/api.sock"]);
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
  const [engine, api] = processSpecs({ python: "/py", apiSock: "/a", engineSock: "/e", pythonPath: "/s", flavor: "rocm", dataDir: "/d", modelsDir: "/m", staticDir: "/s", homeDir: "/h" });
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

test("procs: reload adds --reload and a --reload-dir per dir to the api only", () => {
  const base = { python: "/py", apiSock: "/r/api.sock", engineSock: "/r/engine.sock", pythonPath: "/s", flavor: "cpu", dataDir: "/d", modelsDir: "/m", staticDir: "/s", homeDir: "/h" };
  const [engine, api] = processSpecs({ ...base, reload: { apiDirs: ["/repo/apps/api/app", "/repo/packages/textpipe/textpipe"] } });
  assert.deepEqual(api.args, ["-m", "uvicorn", "app.main:app", "--uds", "/r/api.sock", "--reload", "--reload-dir", "/repo/apps/api/app", "--reload-dir", "/repo/packages/textpipe/textpipe", "--timeout-graceful-shutdown", "1"]);
  assert.deepEqual(engine.args, ["-m", "common.run"]);
  const [, plain] = processSpecs(base);
  assert.deepEqual(plain.args, ["-m", "uvicorn", "app.main:app", "--uds", "/r/api.sock"]);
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

test("procs: parallel engines -- one process and socket each, api gets the socket list", async () => {
  const socks = ["/r/engine.sock", "/r/engine-2.sock", "/r/engine-3.sock"];
  const specs = processSpecs({ python: "/py", apiSock: "/r/api.sock", engineSocks: socks, pythonPath: "/s", flavor: "rocm", dataDir: "/d", modelsDir: "/m", staticDir: "/s", homeDir: "/h", token: "tok" });
  assert.deepEqual(specs.map((s) => s.name), ["engine", "engine-2", "engine-3", "api"]);
  assert.deepEqual(specs.slice(0, 3).map((s) => s.env.ENGINE_UDS), socks);
  for (const s of specs.slice(0, 3)) {
    assert.equal(s.env.ENGINE_TOKEN, "tok");
    assert.equal(s.env.ENGINE_DEVICE, "cuda");
  }
  const api = specs[3];
  assert.equal(api.env.ENGINE_UDS_KOKORO, socks.join(","));
  assert.equal(api.env.ENGINE_UDS, socks[0]);
  assert.equal(api.env.ENGINE_URL_KOKORO, "http://kotoba");

  // up/down handle all of them: spawn 4, signal 4, remove every socket.
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-procs-test-"));
  const all = ["api.sock", "engine.sock", "engine-2.sock", "engine-3.sock", "engine-4.sock"].map((n) => path.join(dir, n));
  const children = [];
  const kills = [];
  const procs = createProcs({
    specs,
    venvDir: "/v",
    logDir: path.join(dir, "logs"),
    pidFile: path.join(dir, "pids.json"),
    spawn: () => {
      const c = fakeChild();
      children.push(c);
      return c;
    },
    kill: (pid, sig) => {
      kills.push([pid, sig]);
      const hit = children.find((c) => c.pid === -pid);
      if (hit) setImmediate(() => hit.exit(null, sig));
    },
    apiSock: all[0],
    engineSocks: all.slice(1),
  });
  for (const f of all) fs.writeFileSync(f, "");
  procs.up();
  assert.equal(children.length, 4);
  assert.deepEqual(Object.keys(JSON.parse(fs.readFileSync(path.join(dir, "pids.json"), "utf8"))).sort(), ["api", "engine", "engine-2", "engine-3"]);
  assert.ok(all.every((f) => !fs.existsSync(f)), "stale sockets of every possible engine are removed");
  await procs.down(1000);
  assert.equal(kills.length, 4);
  assert.ok(kills.every(([, sig]) => sig === "SIGTERM"));
});
