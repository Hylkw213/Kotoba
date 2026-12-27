"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { detect, permissionHelp, missingCxxHeaders, choiceFromSettings } = require("../src/gpu");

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
  assert.deepEqual(detect({ ...host({ exists: ["/dev/kfd"] }), choice: "cpu" }), { flavor: "cpu" });
});

test("gpu: KOTOBA_FLAVOR overrides detection and the remembered choice", () => {
  const usable = host({ exists: ["/dev/kfd"], access: ["/dev/kfd", "/dev/dri/renderD128"] });
  assert.deepEqual(detect({ ...usable, env: { KOTOBA_FLAVOR: "cpu" } }), { flavor: "cpu" });
  assert.deepEqual(detect({ ...host(), env: { KOTOBA_FLAVOR: "rocm" }, choice: "cpu" }), { flavor: "rocm" });
});

test("gpu: unknown KOTOBA_FLAVOR value is ignored", () => {
  assert.deepEqual(detect({ ...host(), env: { KOTOBA_FLAVOR: "metal" } }), { flavor: "cpu" });
});

test("gpu: KOTOBA_FLAVOR=cuda forces the cuda runtime", () => {
  assert.deepEqual(detect({ ...host(), env: { KOTOBA_FLAVOR: "cuda" } }), { flavor: "cuda" });
});

test("gpu: the proprietary NVIDIA driver -> cuda", () => {
  assert.deepEqual(detect(host({ exists: ["/proc/driver/nvidia/version"] })), { flavor: "cuda" });
});

test("gpu: NVIDIA wins over an AMD APU's /dev/kfd", () => {
  const h = host({ exists: ["/dev/kfd", "/proc/driver/nvidia/version"], access: ["/dev/kfd", "/dev/dri/renderD128"] });
  assert.deepEqual(detect(h), { flavor: "cuda" });
});

test("gpu: remembered 'use CPU instead' also wins over NVIDIA", () => {
  assert.deepEqual(detect({ ...host({ exists: ["/proc/driver/nvidia/version"] }), choice: "cpu" }), { flavor: "cpu" });
});

test("gpu: permissionHelp names both groups", () => {
  assert.match(permissionHelp().command, /usermod -aG render,video/);
});

test("gpu: choice=cuda with the NVIDIA driver -> cuda, even with a usable AMD GPU too", () => {
  const h = host({ exists: ["/dev/kfd", "/proc/driver/nvidia/version"], access: ["/dev/kfd", "/dev/dri/renderD128"] });
  assert.deepEqual(detect({ ...h, choice: "cuda" }), { flavor: "cuda" });
});

test("gpu: choice=rocm picks AMD over NVIDIA", () => {
  const h = host({ exists: ["/dev/kfd", "/proc/driver/nvidia/version"], access: ["/dev/kfd", "/dev/dri/renderD128"] });
  assert.deepEqual(detect({ ...h, choice: "rocm" }), { flavor: "rocm" });
});

test("gpu: choice=rocm without access still shows the group fix", () => {
  assert.deepEqual(detect({ ...host({ exists: ["/dev/kfd"] }), choice: "rocm" }), { flavor: "rocm-no-access" });
});

test("gpu: choosing a GPU this computer doesn't have -> cpu, saying which was picked", () => {
  assert.deepEqual(detect({ ...host(), choice: "cuda" }), { flavor: "cpu", fallbackFrom: "cuda" });
  assert.deepEqual(detect({ ...host(), choice: "rocm" }), { flavor: "cpu", fallbackFrom: "rocm" });
});

test("gpu: KOTOBA_FLAVOR still beats the Settings choice", () => {
  assert.deepEqual(detect({ ...host(), env: { KOTOBA_FLAVOR: "cpu" }, choice: "cuda" }), { flavor: "cpu" });
});

test("gpu: choiceFromSettings reads computeDevice, the old preferCpu, else auto", () => {
  assert.equal(choiceFromSettings({}), "auto");
  assert.equal(choiceFromSettings({ preferCpu: true }), "cpu");
  assert.equal(choiceFromSettings({ computeDevice: "rocm", preferCpu: true }), "rocm");
  assert.equal(choiceFromSettings({ computeDevice: "metal" }), "auto");
});

test("gpu: fallbackWarning names the missing GPU", () => {
  const { fallbackWarning } = require("../src/gpu");
  assert.match(fallbackWarning("cuda").detail, /NVIDIA/);
  assert.match(fallbackWarning("rocm").detail, /AMD/);
});

test("gpu: the C++ headers MIOpen compiles against (#363)", () => {
  const none = { list: () => [], exists: () => false };
  const debian = { ID: "debian" };
  assert.equal(missingCxxHeaders({ osRelease: debian, ...none }).command, "sudo apt install -y g++");
  assert.equal(missingCxxHeaders({ osRelease: { ID: "cachyos", ID_LIKE: "arch" }, ...none }).command, "sudo pacman -S --needed gcc");
  assert.equal(missingCxxHeaders({ osRelease: { ID: "fedora" }, ...none }).command, "sudo dnf install -y gcc-c++ libatomic");
  // There, whatever the version.
  const found = { list: (d) => (d === "/usr/include/c++" ? ["12"] : []), exists: (f) => f === "/usr/include/c++/12/type_traits" };
  assert.equal(missingCxxHeaders({ osRelease: debian, ...found }), null);
  // A folder left behind without them.
  assert.ok(missingCxxHeaders({ osRelease: debian, list: () => ["12"], exists: () => false }));
  // A distro that may keep them elsewhere isn't stopped.
  assert.equal(missingCxxHeaders({ osRelease: { ID: "gentoo" }, ...none }), null);
});
