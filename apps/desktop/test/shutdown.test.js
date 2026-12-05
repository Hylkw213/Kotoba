"use strict";
// Windows stop (procs.down with platform "win32"): the api is asked to exit
// cleanly (POST /api/shutdown) before anything is taskkilled.
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { createProcs, processSpecs } = require("../src/procs");

function fakeChild(pid) {
  const c = new EventEmitter();
  c.pid = pid;
  c.stdout = new EventEmitter();
  c.stderr = new EventEmitter();
  c.exit = (code) => {
    c.emit("exit", code, null);
    c.emit("close", code, null);
  };
  return c;
}

// Starts a win32 procs (engine, then the api once the engine has a port)
// and returns it with the fakes. `apiShutdown(api)` stands in for the
// request: what it does to the api child, and what it resolves.
async function started({ apiShutdown }) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-shutdown-test-"));
  const apiSock = { host: "127.0.0.1", port: 0 };
  const engineSock = { host: "127.0.0.1", port: 0 };
  const children = [];
  const killed = [];
  const requests = [];
  let pid = 7000;
  const specs = processSpecs({ python: "py.exe", apiSock, engineSock, pythonPath: "/src", flavor: "cpu", dataDir: "/d", modelsDir: "/m", staticDir: "/s", homeDir: "/h", token: "tok" });
  const byName = (name) => children.find((c) => c.name === name);
  const procs = createProcs({
    specs,
    platform: "win32",
    venvDir: "C:\\rt\\venv-cpu-x",
    logDir: path.join(dir, "logs"),
    pidFile: path.join(dir, "pids.json"),
    spawn: (cmd, args) => {
      const c = fakeChild(pid++);
      children.push({ child: c, name: args.includes("common.run") ? "engine" : "api" });
      return c;
    },
    killTree: (p) => {
      const hit = children.find((c) => c.child.pid === p);
      if (!hit || hit.gone) throw new Error("no such process");
      killed.push(hit.name);
      hit.gone = true;
      setImmediate(() => hit.child.exit(1));
    },
    apiSock,
    engineSock,
    healthGet: async () => ({ status: 503 }),
    requestApiShutdown: async () => {
      requests.push(killed.length);
      return apiShutdown(byName("api"));
    },
  });
  const up = procs.up();
  byName("engine").child.stdout.emit("data", Buffer.from("KOTOBA_LISTENING port=50123\n"));
  await up;
  byName("api").child.stdout.emit("data", Buffer.from("KOTOBA_LISTENING port=50124\n"));
  return { procs, killed, requests };
}

test("windows down: the api exits on its own, then only the engine is taskkilled", async () => {
  const { procs, killed, requests } = await started({
    apiShutdown: (api) => {
      setImmediate(() => {
        api.gone = true;
        api.child.exit(0);
      });
      return { status: 202 };
    },
  });
  await procs.down(1000, 1000);
  assert.deepEqual(requests, [0], "asked once, before any taskkill");
  assert.deepEqual(killed, ["engine"]);
});

test("windows down: an api that doesn't exit in time is taskkilled after the grace period", async () => {
  const { procs, killed } = await started({ apiShutdown: () => ({ status: 202 }) });
  const t = Date.now();
  await procs.down(50, 1000);
  assert.ok(Date.now() - t >= 45, "waited for the api first");
  assert.deepEqual(killed.sort(), ["api", "engine"]);
});

test("windows down: a failed or refused request falls straight back to taskkill", async () => {
  for (const apiShutdown of [
    () => {
      throw new Error("ECONNREFUSED");
    },
    () => ({ status: 401 }),
  ]) {
    const { procs, killed } = await started({ apiShutdown });
    const t = Date.now();
    await procs.down(5000, 1000);
    assert.ok(Date.now() - t < 2000, "no grace wait without a 202");
    assert.deepEqual(killed.sort(), ["api", "engine"]);
  }
});
