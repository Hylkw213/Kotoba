"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const { run, killAll } = require("../src/run");

function fakeChild({ diesOn = ["SIGTERM", "SIGKILL"] } = {}) {
  const c = new EventEmitter();
  c.stdout = new EventEmitter();
  c.stderr = new EventEmitter();
  c.signals = [];
  c.kill = (sig) => {
    c.signals.push(sig);
    if (diesOn.includes(sig)) setImmediate(() => c.emit("close", null));
  };
  return c;
}

test("run: resolves with code/out and unregisters on close", async () => {
  const c = fakeChild();
  const p = run("x", [], { spawn: () => c });
  c.stdout.emit("data", Buffer.from("hi\n"));
  c.emit("close", 0);
  assert.deepEqual(await p, { code: 0, out: "hi\n", killed: false });
  await killAll(); // nothing live: returns at once, kills nothing
  assert.deepEqual(c.signals, []);
});

test("run: spawn throwing resolves as a failed process", async () => {
  const r = await run("x", [], { spawn: () => { throw new Error("nope"); } });
  assert.equal(r.code, -1);
});

test("killAll: SIGTERMs live children; run resolves with killed: true", async () => {
  const a = fakeChild();
  const b = fakeChild();
  const pa = run("a", [], { spawn: () => a });
  const pb = run("b", [], { spawn: () => b });
  await killAll({ graceMs: 1000 });
  assert.deepEqual(a.signals, ["SIGTERM"]);
  assert.deepEqual(b.signals, ["SIGTERM"]);
  assert.equal((await pa).killed, true);
  assert.equal((await pb).killed, true);
});

test("killAll: escalates to SIGKILL after the grace period", async () => {
  const c = fakeChild({ diesOn: ["SIGKILL"] });
  const p = run("stubborn", [], { spawn: () => c });
  await killAll({ graceMs: 50 });
  assert.deepEqual(c.signals, ["SIGTERM", "SIGKILL"]);
  assert.equal((await p).killed, true);
});

test("killAll: a child that already exited is not signalled", async () => {
  const c = fakeChild();
  const p = run("x", [], { spawn: () => c });
  c.emit("close", 1);
  await p;
  await killAll();
  assert.deepEqual(c.signals, []);
});

test("run: a signal stops the process, and one that was aborted before starts none", async () => {
  const stop = new AbortController();
  const started = Date.now();
  const going = run(process.execPath, ["-e", "setInterval(() => {}, 1000)"], { signal: stop.signal, onSpawn: () => setTimeout(() => stop.abort(), 50) });
  assert.equal((await going).killed, true);
  assert.ok(Date.now() - started < 5000);
  assert.equal((await run("no-such-program", [], { signal: stop.signal })).out, "stopped");
});
