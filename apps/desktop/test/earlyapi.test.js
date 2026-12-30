"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const net = require("node:net");
const os = require("node:os");
const path = require("node:path");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const early = require("../src/earlyapi");
const afterPack = require("../build/after-pack");

const skip = process.platform === "win32" ? "Linux only" : false;

function tmp(t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-early-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  return dir;
}

/** Something that waits on a socket like app/serve.py, and the app's end of it. */
async function waiting(t, python = "/venv/bin/python") {
  const socket = path.join(tmp(t), "early.sock");
  const server = net.createServer();
  server.listen(socket);
  await once(server, "listening");
  t.after(() => server.close());
  const theirs = once(server, "connection").then(([c]) => c);
  const mine = await early.connect({ socket, pid: 4321, python });
  assert.ok(mine);
  t.after(() => mine.conn.destroy());
  return { mine, theirs: await theirs, socket };
}

const API = ["/venv/bin/python", ["-m", "app.serve", "--uds", "/s"], { env: { A: "1" } }];

test("fromLauncher: takes what the launcher said out of the environment", () => {
  const env = { KOTOBA_EARLY_API: "/run/s", KOTOBA_EARLY_API_PID: "12", KOTOBA_EARLY_API_PYTHON: "/p", PATH: "/bin" };
  assert.deepEqual(early.fromLauncher(env), { socket: "/run/s", pid: 12, python: "/p" });
  assert.deepEqual(env, { PATH: "/bin" });
  assert.equal(early.fromLauncher(env), null);
});

test("connect: null when nothing waits there", { skip }, async (t) => {
  assert.equal(await early.connect(null), null);
  assert.equal(await early.connect({ socket: path.join(tmp(t), "none"), pid: 2, python: "/p" }), null);
});

test("the api's first start goes to the early one, with its arguments and environment", { skip }, async (t) => {
  const { mine, theirs } = await waiting(t);
  const spawned = [];
  const start = early.spawnWith(mine, { spawn: (...a) => (spawned.push(a), "spawned"), isAlive: () => true });
  assert.equal(start("/venv/bin/python", ["-m", "common.run"], {}), "spawned"); // an engine
  const child = start(...API);
  assert.equal(child.pid, 4321);
  const [line] = await once(theirs, "data");
  assert.deepEqual(JSON.parse(line), { args: ["--uds", "/s"], env: { A: "1" } });
  theirs.write("INFO: hello\n");
  assert.equal(String((await once(child.stdout, "data"))[0]), "INFO: hello\n");
  const exit = once(child, "exit");
  theirs.end();
  assert.deepEqual(await exit, [null, null]);
  await once(child, "close");
  assert.equal(start(...API), "spawned"); // a retry
  assert.equal(spawned.length, 2);
});

test("another Python than the runtime's isn't used, and is let go", { skip }, async (t) => {
  const { mine, theirs } = await waiting(t, "/old/bin/python");
  const start = early.spawnWith(mine, { spawn: () => "spawned", isAlive: () => true });
  theirs.resume();
  const closed = once(theirs, "close");
  assert.equal(start(...API), "spawned");
  await closed;
});

test("its end is seen, also when something it started keeps the connection", { skip }, async (t) => {
  const { mine } = await waiting(t);
  let alive = true;
  const child = early.spawnWith(mine, { spawn: () => assert.fail(), isAlive: () => alive, pollMs: 10 })(...API);
  let exits = 0;
  child.on("exit", () => exits++);
  const keep = setInterval(() => {}, 1000); // the poll alone doesn't hold the app
  await new Promise((r) => setTimeout(r, 50));
  assert.equal(exits, 0);
  alive = false;
  await once(child, "close");
  clearInterval(keep);
  assert.equal(exits, 1);
});

/** A packaged folder: the launcher in place of an "Electron" that says how it was started. */
async function packaged(t) {
  const dir = tmp(t);
  const app = path.join(dir, "My Kotoba");
  fs.mkdirSync(path.join(app, "resources", "resources", "python"), { recursive: true });
  const exe = path.join(app, "kotoba-audiobooks");
  fs.writeFileSync(exe, `#!/bin/sh\nsleep 0.3\nprintf '%s\\n' "electron $$" "$@" "socket=$KOTOBA_EARLY_API" "pid=$KOTOBA_EARLY_API_PID"\n`, { mode: 0o755 });
  await afterPack({ electronPlatformName: "linux", appOutDir: app, packager: { executableName: "kotoba-audiobooks" } });
  const data = path.join(dir, "data");
  const run = path.join(dir, "run");
  fs.mkdirSync(path.join(data, "kotoba", "runtime"), { recursive: true });
  fs.mkdirSync(path.join(run, "kotoba"), { recursive: true });
  const python = path.join(dir, "python");
  const seen = path.join(dir, "seen");
  fs.writeFileSync(python, `#!/bin/sh\nprintf '%s\\n' "python $$" "$@" "path=$PYTHONPATH" "home=$PYTHONHOME" >'${seen}'\n`, { mode: 0o755 });
  const open = async (args = [], from = exe) => {
    const p = spawn(from, args, { env: { PATH: process.env.PATH, HOME: dir, XDG_DATA_HOME: data, XDG_RUNTIME_DIR: run, PYTHONHOME: "/other" } });
    let out = "";
    p.stdout.on("data", (d) => (out += d));
    const [code] = await once(p, "close");
    return { code, pid: p.pid, lines: out.trim().split("\n") };
  };
  return { app, exe, dir, run, python, seen, runtimeDir: path.join(data, "kotoba", "runtime"), open };
}

test("launcher: starts Electron alone until a start has worked", { skip }, async (t) => {
  const p = await packaged(t);
  const { code, pid, lines } = await p.open(["/a b.epub", "--x"]);
  assert.equal(code, 0);
  assert.deepEqual(lines, [`electron ${pid}`, "/a b.epub", "--x", "socket=", "pid="]);
});

test("launcher: then starts the api's Python with it, also through a link", { skip }, async (t) => {
  const p = await packaged(t);
  early.remember(p.runtimeDir, p.python);
  const link = path.join(p.dir, "kotoba-link");
  fs.symlinkSync(p.exe, link);
  const { pid, lines } = await p.open([], link);
  const socket = path.join(p.run, "kotoba", `early-${pid}.sock`);
  const python = fs.readFileSync(p.seen, "utf8").trim().split("\n");
  assert.deepEqual(python.slice(1), ["-m", "app.serve", "--wait", socket, `path=${p.app}/resources/resources/python`, "home="]);
  assert.deepEqual(lines, [`electron ${pid}`, `socket=${socket}`, `pid=${python[0].split(" ")[1]}`]);
});

test("launcher: not when Kotoba is open already, or that Python is gone", { skip }, async (t) => {
  const p = await packaged(t);
  early.remember(p.runtimeDir, p.python);
  fs.writeFileSync(path.join(p.run, "kotoba", "api.sock"), "");
  await p.open();
  fs.rmSync(path.join(p.run, "kotoba", "api.sock"));
  early.remember(p.runtimeDir, path.join(p.dir, "gone"));
  assert.equal((await p.open()).lines[1], "socket=");
  assert.ok(!fs.existsSync(p.seen));
});

test("after-pack leaves the Windows app alone", async (t) => {
  const dir = tmp(t);
  fs.writeFileSync(path.join(dir, "Kotoba.exe"), "exe");
  await afterPack({ electronPlatformName: "win32", appOutDir: dir, packager: { executableName: "Kotoba" } });
  assert.deepEqual(fs.readdirSync(dir), ["Kotoba.exe"]);
});
