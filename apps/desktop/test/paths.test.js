"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { resolvePaths, linkDevSource, firstNotOwned, PYTHON_PACKAGES } = require("../src/paths");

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

test("firstNotOwned: reports the first entry owned by someone else", () => {
  const home = tmpHome();
  fs.mkdirSync(path.join(home, "a", "b"), { recursive: true });
  fs.writeFileSync(path.join(home, "a", "b", "f"), "");
  // Can't chown to root without privileges; ask about another uid instead,
  // which makes the top dir the first mismatch.
  assert.equal(firstNotOwned([path.join(home, "a")], process.getuid() + 1), path.join(home, "a"));
});
