"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { detect } = require("../src/gpu");

test("gpu: no /dev/kfd -> cpu, no GIDs looked up", () => {
  let statCalls = 0;
  const result = detect({
    exists: () => false,
    statGid: () => {
      statCalls++;
      return 999;
    },
    getentGid: () => 999,
  });
  assert.deepEqual(result, { flavor: "cpu" });
  assert.equal(statCalls, 0);
});

test("gpu: /dev/kfd present -> rocm, prefers named-group GIDs", () => {
  const result = detect({
    exists: (p) => p === "/dev/kfd",
    statGid: () => {
      throw new Error("should not be called when getent succeeds");
    },
    getentGid: (name) => (name === "video" ? 44 : 989),
  });
  assert.deepEqual(result, { flavor: "rocm", videoGid: 44, renderGid: 989 });
});

test("gpu: rocm, falls back to device-node owner when getent has no group", () => {
  const result = detect({
    exists: () => true,
    statGid: (p) => (p === "/dev/dri/card0" ? 44 : 989),
    getentGid: () => null,
  });
  assert.deepEqual(result, { flavor: "rocm", videoGid: 44, renderGid: 989 });
});

test("gpu: rocm, GIDs stay undefined when neither source has an answer", () => {
  const result = detect({
    exists: () => true,
    statGid: () => null,
    getentGid: () => null,
  });
  assert.deepEqual(result, { flavor: "rocm", videoGid: undefined, renderGid: undefined });
});
