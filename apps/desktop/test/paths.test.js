"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { resolvePaths, baseDir, logDir, ensureSocketDir, MAX_SOCKET_PATH_BYTES, linkDevSource, firstNotOwned, firstNotWritable, folderProblem, cantMakeProblem, PYTHON_PACKAGES } = require("../src/paths");

// Uses a real temp dir (not a mocked fs) -- resolvePaths' job is exactly
// "create these real directories", so faking fs would test nothing.
function tmpHome() {
  return fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-paths-test-"));
}

test("paths: no XDG_DATA_HOME -> ~/.local/share/kotoba, dirs created", () => {
  const home = tmpHome();
  const result = resolvePaths({ env: {}, homeDir: home, resourcesDir: "/opt/kotoba/resources" });
  assert.equal(result.dataDir, path.join(home, ".local", "share", "kotoba", "data"));
  assert.equal(result.modelsDir, path.join(home, ".local", "share", "kotoba", "models"));
  assert.equal(result.runtimeDir, path.join(home, ".local", "share", "kotoba", "runtime"));
  assert.equal(result.pythonPath, "/opt/kotoba/resources/python");
  assert.equal(result.staticDir, "/opt/kotoba/resources/python/static");
  assert.equal(result.lockDir, "/opt/kotoba/resources/runtime");
  assert.equal(result.uv, "/opt/kotoba/resources/bin/uv");
  assert.ok(fs.statSync(result.dataDir).isDirectory());
  assert.ok(fs.statSync(result.modelsDir).isDirectory());
});

test("paths: XDG_DATA_HOME set -> used instead of ~/.local/share", () => {
  const home = tmpHome();
  const xdg = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-xdg-test-"));
  const result = resolvePaths({ env: { XDG_DATA_HOME: xdg }, homeDir: home, resourcesDir: "/opt/kotoba/resources" });
  assert.equal(result.dataDir, path.join(xdg, "kotoba", "data"));
  assert.equal(result.modelsDir, path.join(xdg, "kotoba", "models"));
  assert.ok(fs.statSync(result.dataDir).isDirectory());
  assert.ok(fs.statSync(result.modelsDir).isDirectory());
});

test("paths: idempotent -- calling twice doesn't throw on existing dirs", () => {
  const home = tmpHome();
  const opts = { env: {}, homeDir: home, resourcesDir: "/opt/kotoba/resources" };
  resolvePaths(opts);
  assert.doesNotThrow(() => resolvePaths(opts));
});

test("paths: dev mode -> source, SPA and lock files from the checkout, uv from PATH", () => {
  const home = tmpHome();
  const result = resolvePaths({ env: {}, homeDir: home, resourcesDir: "/ignored", dev: true, repoDir: "/repo" });
  assert.equal(result.pythonPath, path.join(home, ".local", "share", "kotoba", "runtime", "dev-src"));
  assert.equal(result.staticDir, "/repo/apps/web/dist");
  assert.equal(result.lockDir, "/repo/apps/desktop/runtime");
  assert.equal(result.uv, null);
});

test("paths: linkDevSource symlinks every python package into the checkout, replacing old links", () => {
  const dir = path.join(tmpHome(), "dev-src");
  linkDevSource(dir, "/repo");
  linkDevSource(dir, "/repo"); // second call must not trip over existing links
  assert.deepEqual(fs.readdirSync(dir).sort(), Object.keys(PYTHON_PACKAGES).sort());
  assert.equal(fs.readlinkSync(path.join(dir, "engine_kokoro")), "/repo/engines/kokoro");
  assert.equal(fs.readlinkSync(path.join(dir, "app")), "/repo/apps/api/app");
});

test("firstNotOwned: null when everything is ours, missing dirs ignored", () => {
  const home = tmpHome();
  fs.mkdirSync(path.join(home, "a", "b"), { recursive: true });
  fs.writeFileSync(path.join(home, "a", "b", "f"), "");
  assert.equal(firstNotOwned([path.join(home, "a"), path.join(home, "nope")], process.getuid()), null);
});

test("firstNotOwned: deep: false looks at the folders and what is right in them", (t) => {
  const home = tmpHome();
  fs.mkdirSync(path.join(home, "a", "b"), { recursive: true });
  fs.writeFileSync(path.join(home, "a", "b", "f"), "");
  const seen = [];
  const lstat = fs.lstatSync;
  t.mock.method(fs, "lstatSync", (p, ...rest) => (seen.push(path.relative(home, String(p))), lstat(p, ...rest)));
  assert.equal(firstNotOwned([path.join(home, "a")], process.getuid(), { deep: false }), null);
  assert.deepEqual(seen, ["a", "a/b"]);
});

test("firstNotOwned: reports the first entry owned by someone else", () => {
  const home = tmpHome();
  fs.mkdirSync(path.join(home, "a", "b"), { recursive: true });
  fs.writeFileSync(path.join(home, "a", "b", "f"), "");
  // Can't chown to root without privileges; ask about another uid instead,
  // which makes the top dir the first mismatch.
  assert.equal(firstNotOwned([path.join(home, "a")], process.getuid() + 1), path.join(home, "a"));
});

test("paths: sockets live in $XDG_RUNTIME_DIR/kotoba (0700) when set", () => {
  const home = tmpHome();
  const rt = fs.mkdtempSync(path.join(os.tmpdir(), "kt-rt-"));
  const r = resolvePaths({ env: { XDG_RUNTIME_DIR: rt }, homeDir: home, resourcesDir: "/x" });
  assert.equal(r.socketDir, path.join(rt, "kotoba"));
  assert.equal(r.apiSock, path.join(rt, "kotoba", "api.sock"));
  assert.equal(r.engineSocks.kokoro[0], path.join(rt, "kotoba", "engine.sock"));
  assert.equal(fs.statSync(r.socketDir).mode & 0o777, 0o700);
});

test("paths: no XDG_RUNTIME_DIR -> <data base>/run", () => {
  const home = tmpHome();
  const r = resolvePaths({ env: {}, homeDir: home, resourcesDir: "/x" });
  assert.equal(r.socketDir, path.join(home, ".local", "share", "kotoba", "run"));
  assert.equal(fs.statSync(r.socketDir).mode & 0o777, 0o700);
});

test("paths: a socket path over 107 bytes falls back to /tmp/kotoba-<uid> (0700)", () => {
  const home = tmpHome();
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "kt-tmp-"));
  const longRt = "/" + "a".repeat(120);
  const r = ensureSocketDir({ env: { XDG_RUNTIME_DIR: longRt }, base: path.join(home, "b"), uid: process.getuid(), tmpDir: tmp });
  assert.equal(r, path.join(tmp, `kotoba-${process.getuid()}`));
  assert.equal(fs.statSync(r).mode & 0o777, 0o700);
  assert.ok(Buffer.byteLength(path.join(r, "engine.sock")) <= MAX_SOCKET_PATH_BYTES);
});

test("paths: fallback dir owned by someone else is refused", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "kt-tmp-"));
  assert.throws(
    () => ensureSocketDir({ env: { XDG_RUNTIME_DIR: "/" + "a".repeat(120) }, base: "/b", uid: process.getuid() + 1, tmpDir: tmp }),
    /not a directory owned by you/,
  );
});

test("paths: baseDir/logDir honour XDG_DATA_HOME, else the home default", () => {
  assert.equal(baseDir({ env: {}, homeDir: "/h" }), path.join("/h", ".local", "share", "kotoba"));
  assert.equal(baseDir({ env: { XDG_DATA_HOME: "/x" }, homeDir: "/h" }), "/x/kotoba");
  assert.equal(logDir({ env: { XDG_DATA_HOME: "/x" }, homeDir: "/h" }), "/x/kotoba/logs");
});

test("paths: engineSocks lists every possible engine socket and all fit the length limit", () => {
  const r = resolvePaths({ env: { XDG_RUNTIME_DIR: tmpHome() }, homeDir: tmpHome(), resourcesDir: "/x" });
  assert.deepEqual(Object.keys(r.engineSocks), ["kokoro", "kitten", "zonos", "voxcpm"]);
  assert.deepEqual(r.engineSocks.kitten.slice(0, 2).map((p) => path.basename(p)), ["engine-kitten.sock", "engine-kitten-2.sock"]);
  assert.deepEqual(r.engineSocks.kokoro.map((p) => path.basename(p)), ["engine.sock", ...Array.from({ length: 23 }, (_, i) => `engine-${i + 2}.sock`)]);
  assert.ok(Object.values(r.engineSocks).flat().every((f) => Buffer.byteLength(f) <= MAX_SOCKET_PATH_BYTES));
});

test("paths: a runtime dir only just too long for the longest socket name falls back to /tmp", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "kt-tmp-"));
  // fits engine-voxcpm.sock but not engine-voxcpm-24.sock
  const room = MAX_SOCKET_PATH_BYTES - Buffer.byteLength("/kotoba/engine-voxcpm-24.sock") + 1;
  const rt = "/" + "a".repeat(room - 1);
  const r = ensureSocketDir({ env: { XDG_RUNTIME_DIR: rt }, base: "/b", uid: process.getuid(), tmpDir: tmp });
  assert.equal(r, path.join(tmp, `kotoba-${process.getuid()}`));
});


test("firstNotWritable: null when everything can be written, missing dirs ignored (#244)", () => {
  const home = tmpHome();
  fs.mkdirSync(path.join(home, "data"));
  fs.writeFileSync(path.join(home, "data", "kotoba.sqlite"), "");
  assert.equal(firstNotWritable([path.join(home, "data"), path.join(home, "nope")]), null);
  assert.deepEqual(fs.readdirSync(path.join(home, "data")), ["kotoba.sqlite"]); // the probe is gone
});

test("firstNotWritable: a folder or a file in it that can't be written (#244)", { skip: process.platform === "win32" || process.getuid() === 0 }, () => {
  const home = tmpHome();
  const data = path.join(home, "data");
  fs.mkdirSync(data);
  fs.writeFileSync(path.join(data, "kotoba.sqlite"), "");
  fs.chmodSync(path.join(data, "kotoba.sqlite"), 0o444);
  assert.deepEqual(firstNotWritable([data]), { path: path.join(data, "kotoba.sqlite"), code: "EACCES" });
  fs.chmodSync(data, 0o555);
  try {
    assert.deepEqual(firstNotWritable([data]), { path: data, code: "EACCES" });
  } finally {
    fs.chmodSync(data, 0o755);
  }
});

test("firstNotWritable: a read-only disk, and what the start screen says (#244)", () => {
  const erofs = () => Object.assign(new Error("read-only file system"), { code: "EROFS" });
  const fakeFs = {
    statSync: () => ({ isDirectory: () => true }),
    readdirSync: () => [],
    writeFileSync: () => {
      throw erofs();
    },
    unlinkSync: () => {},
    accessSync: () => {},
  };
  const found = firstNotWritable(["/home/u/.local/share/kotoba/data"], fakeFs);
  assert.deepEqual(found, { path: "/home/u/.local/share/kotoba/data", code: "EROFS" });
  const problem = folderProblem(["/home/u/.local/share/kotoba/data"], { fsImpl: fakeFs });
  assert.equal(problem.text, "Kotoba can't write to its data folder");
  assert.match(problem.advice, /^\/home\/u\/\.local\/share\/kotoba\/data can't be written to\. The disk it is on is read-only/);
  assert.match(problem.details, /Error: EROFS/);
  assert.deepEqual(problem.buttons, [{ id: "retry", label: "Check again" }]);
});

test("folderProblem: null when all is well; another user's files come first (#244)", () => {
  const home = tmpHome();
  fs.mkdirSync(path.join(home, "data"));
  assert.equal(folderProblem([path.join(home, "data")], { uid: process.getuid?.() ?? null }), null);
  if (process.getuid) {
    const p = folderProblem([path.join(home, "data")], { uid: process.getuid() + 1, user: "me" });
    assert.equal(p.text, "Kotoba can't write to its own files");
    assert.equal(p.command, `sudo chown -R me: ${home}`);
  }
});

test("a first start that can't make its folders says which and why", { skip: process.platform === "win32" || process.getuid() === 0 }, () => {
  const home = tmpHome();
  const base = path.join(home, ".local", "share", "kotoba");
  const problem = () => {
    try {
      resolvePaths({ env: {}, homeDir: home, resourcesDir: "/opt/kotoba/resources" });
    } catch (err) {
      return cantMakeProblem(err);
    }
  };
  fs.mkdirSync(base, { recursive: true });
  fs.chmodSync(base, 0o500);
  try {
    assert.equal(problem().text, "Kotoba can't write to its data folder");
    assert.match(problem().advice, /kotoba\/data can't be written to/);
  } finally {
    fs.chmodSync(base, 0o700);
  }
  fs.rmdirSync(base);
  fs.writeFileSync(base, "a file");
  assert.match(problem().advice, /isn't a folder is in the way/);
  assert.equal(cantMakeProblem(new Error("something else")), null);

  // Ours, but closed.
  const closed = path.join(home, "closed");
  fs.mkdirSync(closed);
  fs.chmodSync(closed, 0);
  try {
    assert.equal(folderProblem([closed], { uid: process.getuid() }).text, "Kotoba can't write to its data folder");
  } finally {
    fs.chmodSync(closed, 0o700);
  }
});
