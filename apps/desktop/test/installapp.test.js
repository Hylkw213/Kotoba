const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { spawnSync } = require("node:child_process");

test("install-app.sh installs the dependencies of this version, also over an earlier one's", { skip: process.platform === "win32" }, (t) => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-install-"));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const script = (file, text) => {
    fs.mkdirSync(path.dirname(path.join(root, file)), { recursive: true });
    fs.writeFileSync(path.join(root, file), `#!/bin/sh\n${text}\n`, { mode: 0o755 });
  };
  fs.mkdirSync(path.join(root, "scripts"));
  fs.copyFileSync(path.join(__dirname, "..", "..", "..", "scripts", "install-app.sh"), path.join(root, "scripts", "install-app.sh"));
  script("scripts/assemble-desktop-resources.sh", "true");
  script("bin/pgrep", "exit 1"); // Kotoba isn't open
  script("bin/npm", 'echo "npm $*" >> "$CALLS"');
  script("bin/npx", 'echo "npx $*" >> "$CALLS"; mkdir -p dist; : > dist/Kotoba-9.9.9-x86_64.pacman');
  const desktop = path.join(root, "apps", "desktop");
  fs.mkdirSync(path.join(desktop, "node_modules"), { recursive: true });
  fs.writeFileSync(path.join(desktop, "package.json"), '{"version":"9.9.9"}');

  const calls = path.join(root, "calls");
  const done = spawnSync("bash", [path.join(root, "scripts", "install-app.sh"), "--no-install"], {
    env: { ...process.env, PATH: `${path.join(root, "bin")}:${process.env.PATH}`, CALLS: calls },
    encoding: "utf8",
  });
  assert.equal(done.status, 0, done.stderr);
  assert.deepEqual(fs.readFileSync(calls, "utf8").trim().split("\n"), ["npm ci", "npx electron-builder --linux pacman"]);
});
