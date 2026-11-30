"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { detect, engineCount, permissionHelp } = require("../src/gpu");

// A host described as data: which paths exist and which this user can open.
function host({ exists = [], access = [], renderNodes = ["/dev/dri/renderD128"] } = {}) {
  return {
    exists: (p) => exists.includes(p),
    canAccess: (p) => access.includes(p),
    renderNodes: () => renderNodes,
  };
}

test("gpu: no /dev/kfd -> cpu", () => {
  assert.deepEqual(detect(host()), { flavor: "cpu" });
});

test("gpu: /dev/kfd and a render node both accessible -> rocm", () => {
  const h = host({ exists: ["/dev/kfd"], access: ["/dev/kfd", "/dev/dri/renderD128"] });
  assert.deepEqual(detect(h), { flavor: "rocm" });
});

test("gpu: any one accessible render node is enough", () => {
  const h = host({
    exists: ["/dev/kfd"],
    access: ["/dev/kfd", "/dev/dri/renderD129"],
    renderNodes: ["/dev/dri/renderD128", "/dev/dri/renderD129"],
  });
  assert.deepEqual(detect(h), { flavor: "rocm" });
});

test("gpu: /dev/kfd present but not openable -> rocm-no-access, not a silent cpu fallback", () => {
  assert.deepEqual(detect(host({ exists: ["/dev/kfd"] })), { flavor: "rocm-no-access" });
});

test("gpu: /dev/kfd openable but no render node -> rocm-no-access", () => {
  const h = host({ exists: ["/dev/kfd"], access: ["/dev/kfd"], renderNodes: [] });
  assert.deepEqual(detect(h), { flavor: "rocm-no-access" });
});

test("gpu: remembered 'use CPU instead' wins over an inaccessible GPU", () => {
  assert.deepEqual(detect({ ...host({ exists: ["/dev/kfd"] }), preferCpu: true }), { flavor: "cpu" });
});

test("gpu: KOTOBA_FLAVOR overrides detection and the remembered choice", () => {
  const usable = host({ exists: ["/dev/kfd"], access: ["/dev/kfd", "/dev/dri/renderD128"] });
  assert.deepEqual(detect({ ...usable, env: { KOTOBA_FLAVOR: "cpu" } }), { flavor: "cpu" });
  assert.deepEqual(detect({ ...host(), env: { KOTOBA_FLAVOR: "rocm" }, preferCpu: true }), { flavor: "rocm" });
});

test("gpu: unknown KOTOBA_FLAVOR value is ignored", () => {
  assert.deepEqual(detect({ ...host(), env: { KOTOBA_FLAVOR: "cuda" } }), { flavor: "cpu" });
});

test("gpu: permissionHelp names both groups", () => {
  assert.match(permissionHelp().command, /usermod -aG render,video/);
});

test("gpu: engineCount -- the requested number on rocm (clamped 1-4), always 1 on cpu", () => {
  assert.equal(engineCount({ flavor: "rocm", requested: 3 }), 3);
  assert.equal(engineCount({ flavor: "rocm", requested: 9 }), 4);
  assert.equal(engineCount({ flavor: "rocm", requested: 0 }), 1);
  assert.equal(engineCount({ flavor: "rocm", requested: undefined }), 1);
  assert.equal(engineCount({ flavor: "cpu", requested: 4 }), 1);
  assert.equal(engineCount({ flavor: "rocm-no-access", requested: 4 }), 1);
});
