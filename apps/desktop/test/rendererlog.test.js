"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const { createRendererLog, formatLine, rotateIfLarge, isLoggable } = require("../src/rendererlog");

const T = new Date("2026-10-31T12:00:00.000Z");

function fakeFs(files = {}) {
  return {
    files,
    mkdirSync() {},
    statSync(f) {
      if (!(f in files)) throw new Error("ENOENT");
      return { size: files[f].length };
    },
    renameSync(a, b) {
      files[b] = files[a];
      delete files[a];
    },
    appendFileSync(f, d) {
      files[f] = (files[f] || "") + d;
    },
  };
}

test("rendererlog: formatLine has timestamp, level, message, source:line", () => {
  assert.equal(
    formatLine({ now: T, level: "error", message: "boom", sourceId: "kotoba://app/a.js", lineNumber: 7 }),
    "2026-10-31T12:00:00.000Z [ERROR] boom (kotoba://app/a.js:7)\n",
  );
});

test("rendererlog: only warning and error (string or legacy numeric) are loggable", () => {
  assert.equal(isLoggable("warning"), true);
  assert.equal(isLoggable("error"), true);
  assert.equal(isLoggable("info"), false);
  assert.equal(isLoggable("debug"), false);
  assert.equal(isLoggable(2), true);
  assert.equal(isLoggable(3), true);
  assert.equal(isLoggable(1), false);
});

test("rendererlog: rotates past the cap, keeping one old copy", () => {
  const fs = fakeFs({ "/l/renderer.log": "x".repeat(20), "/l/renderer.log.1": "older" });
  assert.equal(rotateIfLarge({ fs, file: "/l/renderer.log", maxBytes: 10 }), true);
  assert.equal(fs.files["/l/renderer.log.1"], "x".repeat(20));
  assert.ok(!("/l/renderer.log" in fs.files));
});

test("rendererlog: no rotation when small or missing", () => {
  assert.equal(rotateIfLarge({ fs: fakeFs({ "/f": "abc" }), file: "/f", maxBytes: 10 }), false);
  assert.equal(rotateIfLarge({ fs: fakeFs(), file: "/f", maxBytes: 10 }), false);
});

test("rendererlog: attach logs warnings/errors and crash events, skips info", () => {
  const fs = fakeFs();
  const log = createRendererLog({ fs, logDir: "/l", now: () => T });
  const wc = new EventEmitter();
  log.attach(wc, "app");
  wc.emit("console-message", { level: "info", message: "hi", sourceId: "s", lineNumber: 1 });
  wc.emit("console-message", { level: "error", message: "bad", sourceId: "s.js", lineNumber: 3 });
  wc.emit("render-process-gone", {}, { reason: "crashed", exitCode: 9 });
  wc.emit("unresponsive");
  wc.emit("preload-error", {}, "/p.js", new Error("nope"));
  const out = fs.files["/l/renderer.log"];
  assert.ok(!out.includes("hi"));
  assert.match(out, /\[ERROR\] \[app\] bad \(s\.js:3\)/);
  assert.match(out, /render-process-gone: reason=crashed exitCode=9/);
  assert.match(out, /\[WARNING\] \[app\] unresponsive/);
  assert.match(out, /preload-error: \/p\.js: Error: nope/);
});

test("rendererlog: the console-message listener takes only the details object", () => {
  // Electron warns about the deprecated positional arguments whenever a
  // listener declares more than one parameter.
  const wc = new EventEmitter();
  createRendererLog({ fs: fakeFs(), logDir: "/l", now: () => T }).attach(wc, "splash");
  const [listener] = wc.listeners("console-message");
  assert.equal(listener.length, 1);
});

test("rendererlog: a numeric level in the details object still works", () => {
  const fs = fakeFs();
  const wc = new EventEmitter();
  createRendererLog({ fs, logDir: "/l", now: () => T }).attach(wc, "splash");
  wc.emit("console-message", { level: 2, message: "numeric", sourceId: "x.js", lineNumber: 5 });
  assert.match(fs.files["/l/renderer.log"], /\[WARNING\] \[splash\] numeric \(x\.js:5\)/);
});

test("rendererlog: never throws when fs fails", () => {
  const boom = () => { throw new Error("x"); };
  const log = createRendererLog({ fs: { mkdirSync: boom, statSync: boom, appendFileSync: boom }, logDir: "/l" });
  assert.doesNotThrow(() => log.event("error", "m"));
});
