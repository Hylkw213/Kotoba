// scripts/release-manifest.py (#318) writes the release.json that
// src/updateinstall.js reads (#319): run it on a folder of fake packages and
// check the app accepts what it writes, with the right kinds and hashes.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { spawnSync } = require("node:child_process");

const { parseManifest, KINDS } = require("../src/updateinstall");
const { isNewer, isTestVersion } = require("../src/updates");

const REPO = path.join(__dirname, "..", "..", "..");
const SCRIPT = path.join(REPO, "scripts", "release-manifest.py");

function run(args) {
  const r = spawnSync("python3", ["-I", SCRIPT, ...args], { encoding: "utf8" });
  return { code: r.status, out: r.stdout, err: r.stderr };
}

function folder(files) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-manifest-"));
  for (const [name, body] of Object.entries(files)) fs.writeFileSync(path.join(dir, name), body);
  return dir;
}

const sha = (s) => crypto.createHash("sha256").update(s).digest("hex");
const schema = () => Number(/^SCHEMA_VERSION\s*=\s*(\d+)\s*$/m.exec(fs.readFileSync(path.join(REPO, "apps/api/app/db.py"), "utf8"))[1]);

const RELEASE = {
  "Kotoba-1.2.0-x86_64.AppImage": "appimage!",
  "Kotoba-1.2.0-windows-x64-setup.exe": "nsis installer",
  "kotoba-audiobooks_1.2.0_amd64.deb": "deb",
  "kotoba-audiobooks-1.2.0.pacman": "pacman pkg",
  "Kotoba-1.2.0-x86_64.tar.gz": "tarball",
  "SHA256SUMS.txt": "sums",
  "Kotoba-1.2.0.apk": "apk",
};

test("a release's manifest lists every package with its kind, size and hash, and the app reads it", () => {
  const dir = folder(RELEASE);
  const r = run([dir, "--version", "1.2.0", "--require", KINDS.join(",")]);
  assert.equal(r.code, 0, r.err);
  const json = JSON.parse(r.out);
  assert.equal(json.schema, schema());
  assert.deepEqual(
    Object.fromEntries(json.files.map((f) => [f.kind, f.name])),
    {
      appimage: "Kotoba-1.2.0-x86_64.AppImage",
      nsis: "Kotoba-1.2.0-windows-x64-setup.exe",
      deb: "kotoba-audiobooks_1.2.0_amd64.deb",
      pacman: "kotoba-audiobooks-1.2.0.pacman",
      "tar.gz": "Kotoba-1.2.0-x86_64.tar.gz",
    },
  );
  const parsed = parseManifest(json, "1.2.0");
  assert.ok(parsed, "updateinstall.js refuses the script's manifest");
  assert.equal(parsed.files.length, KINDS.length, "the app dropped a file the script wrote");
  for (const f of parsed.files) {
    assert.equal(f.size, Buffer.byteLength(RELEASE[f.name]));
    assert.equal(f.sha256, sha(RELEASE[f.name]));
  }
  assert.equal(parsed.schema, schema());
});

test("a test build: a pre-release version the app reads", () => {
  const dir = folder({
    "Kotoba-1.1.0-dev.57-x86_64.AppImage": "a",
    "Kotoba-1.1.0-dev.57-windows-x64-setup.exe": "b",
    "kotoba-audiobooks_1.1.0-dev.57_amd64.deb": "c",
  });
  const dev = run(["--dev-version", "57"]);
  assert.equal(dev.code, 0, dev.err);
  const pkg = JSON.parse(fs.readFileSync(path.join(__dirname, "..", "package.json"), "utf8")).version.split(".");
  const version = dev.out.trim();
  assert.equal(version, `${pkg[0]}.${Number(pkg[1]) + 1}.0-dev.57`);
  const r = run([dir, "--version", version, "--require", "appimage,nsis,deb"]);
  assert.equal(r.code, 0, r.err);
  const json = JSON.parse(r.out);
  // updates.js (#321) takes it as a test build, newer than this version
  // and older than the release it leads to.
  assert.ok(isTestVersion(json.version), "updates.js doesn't take it as a test build");
  assert.ok(isNewer(version, pkg.join(".")));
  assert.ok(isNewer(`${pkg[0]}.${Number(pkg[1]) + 1}.0`, version));
  const parsed = parseManifest(json, version);
  assert.ok(parsed);
  assert.deepEqual(parsed.files.map((f) => f.kind).sort(), ["appimage", "deb", "nsis"]);
});

test("the phone app's version code grows from release to test build to release", () => {
  const code = (v) => {
    const r = run(["--version-code", v]);
    return r.code === 0 ? Number(r.out) : null;
  };
  const order = ["1.1.0", "1.1.1", "1.2.0-dev.13", "1.2.0-dev.14", "1.2.0-dev.9998", "1.2.0", "1.3.0-dev.15", "2.0.0", "20.99.99"];
  const codes = order.map(code);
  assert.deepEqual(codes.slice(0, 3), [101009999, 101019999, 102000013]);
  for (let i = 1; i < codes.length; i++) assert.ok(codes[i] > codes[i - 1], `${order[i]} isn't above ${order[i - 1]}`);
  assert.ok(codes.at(-1) <= 2100000000, "over Android's limit");
  for (const bad of ["1.2.0-dev.0", "1.2.0-dev.9999", "1.100.0", "21.0.0", "v1.2.0", "1.2"]) assert.equal(code(bad), null, bad);
});

test("a missing required kind, two of one kind, or a bad version is an error", () => {
  const noWin = folder({ "Kotoba-1.2.0-x86_64.AppImage": "a" });
  let r = run([noWin, "--version", "1.2.0", "--require", "appimage,nsis"]);
  assert.notEqual(r.code, 0);
  assert.match(r.err, /no nsis file/);

  const two = folder({ "Kotoba-1.2.0-x86_64.AppImage": "a", "Kotoba-1.1.0-x86_64.AppImage": "b" });
  r = run([two, "--version", "1.2.0"]);
  assert.notEqual(r.code, 0);
  assert.match(r.err, /two appimage files/);

  r = run([noWin, "--version", "v1.2.0"]);
  assert.notEqual(r.code, 0);
  r = run([noWin, "--version", "1.2.0", "--require", "exe"]);
  assert.notEqual(r.code, 0);
});

test("the fixture updateinstall's tests use has the shape the script writes", () => {
  const fixture = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/release/release.json"), "utf8"));
  const dir = folder({ "Kotoba-1.2.0-x86_64.AppImage": "a" });
  const written = JSON.parse(run([dir, "--version", "1.2.0"]).out);
  assert.deepEqual(Object.keys(fixture).sort(), Object.keys(written).sort());
  assert.deepEqual(Object.keys(fixture.files[0]).sort(), Object.keys(written.files[0]).sort());
  assert.deepEqual(fixture.files.map((f) => f.kind).sort(), [...KINDS].sort());
});
