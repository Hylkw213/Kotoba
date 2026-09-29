"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { resolvePaths } = require("../src/paths");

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
  assert.equal(result.composeFile, "/opt/kotoba/resources/compose.yml");
  assert.equal(result.rocmOverlay, "/opt/kotoba/resources/compose.rocm.yml");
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
