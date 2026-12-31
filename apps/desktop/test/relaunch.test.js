"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { spawn } = require("node:child_process");
const { relaunch, cleanEnv, inheritedFds } = require("../src/relaunch");

const skip = process.platform === "win32" ? "AppImages are Linux only" : false;

test("an AppImage is opened again once this process is gone, with its arguments", { skip }, async (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-relaunch-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const appImage = path.join(dir, "My Kotoba.AppImage");
  const out = path.join(dir, "out");
  fs.writeFileSync(appImage, `#!/bin/sh\nprintf '%s\\n' "$@" "PATH=$PATH" "APPDIR=$APPDIR" > '${out}.part'; mv '${out}.part' '${out}'\n`, { mode: 0o755 });
  const kotoba = spawn("sleep", ["30"]); // stands in for the running app
  relaunch({
    app: { relaunch: () => assert.fail("app.relaunch() doesn't work from an AppImage") },
    args: ["--a b", "$HOME"],
    env: { PATH: `/tmp/.mount_x/usr/bin:${process.env.PATH}`, APPDIR: "/tmp/.mount_x", APPIMAGE: appImage },
    pid: kotoba.pid,
  });
  await new Promise((r) => setTimeout(r, 600));
  assert.ok(!fs.existsSync(out), "started while Kotoba still ran");
  kotoba.kill();
  for (let i = 0; i < 100 && !fs.existsSync(out); i++) await new Promise((r) => setTimeout(r, 50));
  assert.equal(fs.readFileSync(out, "utf8"), `--a b\n$HOME\nPATH=${process.env.PATH}\nAPPDIR=\n`);
});

test("a launcher that never collects its ended children doesn't hold the restart up", { skip }, async (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-relaunch-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const appImage = path.join(dir, "Kotoba.AppImage");
  const out = path.join(dir, "out");
  fs.writeFileSync(appImage, `#!/bin/sh\ntouch '${out}'\n`, { mode: 0o755 });
  // The inner shell ends at once; its parent became `sleep`, which never waits for it.
  const launcher = spawn("/bin/sh", ["-c", "sh -c 'echo $$' & exec sleep 30"], { stdio: ["ignore", "pipe", "ignore"] });
  t.after(() => launcher.kill());
  const pid = Number(await new Promise((r) => launcher.stdout.once("data", (d) => r(String(d)))));
  relaunch({ app: { relaunch: () => {} }, args: [], env: { ...process.env, APPIMAGE: appImage }, pid });
  for (let i = 0; i < 60 && !fs.existsSync(out); i++) await new Promise((r) => setTimeout(r, 50));
  assert.ok(fs.existsSync(out));
});

test("open files the child would inherit become /dev/null", { skip }, async (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-relaunch-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  // /proc/self as Chromium leaves it: 35 not marked close-on-exec, 40 is.
  fs.mkdirSync(path.join(dir, "fd"));
  fs.mkdirSync(path.join(dir, "fdinfo"));
  for (const [fd, flags] of [["1", "0100001"], ["35", "0100000"], ["40", "02100000"], ["41", null]]) {
    fs.writeFileSync(path.join(dir, "fd", fd), "");
    if (flags) fs.writeFileSync(path.join(dir, "fdinfo", fd), `pos:\t0\nflags:\t${flags}\nmnt_id:\t30\n`);
  }
  assert.deepEqual(inheritedFds(dir), [35]);
  assert.deepEqual(inheritedFds(path.join(dir, "missing")), []);

  const appImage = path.join(dir, "Kotoba.AppImage");
  const out = path.join(dir, "out");
  fs.writeFileSync(appImage, `#!/bin/sh\nls -l /proc/$$/fd > '${out}.part'; mv '${out}.part' '${out}'\n`, { mode: 0o755 });
  relaunch({ app: { relaunch: () => {} }, args: [], env: { ...process.env, APPIMAGE: appImage }, pid: 2 ** 30, fds: [35] });
  for (let i = 0; i < 100 && !fs.existsSync(out); i++) await new Promise((r) => setTimeout(r, 50));
  assert.match(fs.readFileSync(out, "utf8"), / 35 -> \/dev\/null/);
});

test("anything but an AppImage uses Electron's own relaunch", () => {
  const calls = [];
  relaunch({ app: { relaunch: (o) => calls.push(o) }, args: ["x"], env: {}, spawn: () => assert.fail("no helper needed") });
  assert.deepEqual(calls, [{ args: ["x"] }]);
});

test("cleanEnv drops only what points into the mount", () => {
  assert.deepEqual(cleanEnv({ APPDIR: "/m", APPIMAGE: "/a", OWD: "/", ARGV0: "a", LD_LIBRARY_PATH: "/m/usr/lib", XDG_DATA_DIRS: "/m/share:/usr/share", HOME: "/media" }), {
    XDG_DATA_DIRS: "/usr/share",
    HOME: "/media",
  });
});
