"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { createProgressReporter, formatBytes, formatDuration, PYTHON_WEIGHT, REST_WEIGHT, FINISH_WEIGHT } = require("../src/progress");

function reporter(opts = {}) {
  const events = [];
  let t = 0;
  const r = createProgressReporter((e) => events.push(e), { now: () => t, ...opts });
  return { r, events, tick: (ms) => (t += ms) };
}

test("progress: formatting", () => {
  assert.equal(formatBytes(6.2e9), "6.2 GB");
  assert.equal(formatBytes(350e6), "350 MB");
  assert.equal(formatBytes(10), "1 MB");
  assert.equal(formatBytes(0), "0 MB");
  assert.equal(formatDuration(30), "less than a minute left");
  assert.equal(formatDuration(600), "about 10 min left");
  assert.equal(formatDuration(3600 + 20 * 60), "about 1 h 20 min left");
  assert.equal(formatDuration(0), "");
});

test("progress: the big downloads weigh what they are, bytes against bytes", () => {
  const { r, events, tick } = reporter();
  r.setBigTotal(6e9);
  r.done("python");
  const total = PYTHON_WEIGHT + 6e9 + REST_WEIGHT + FINISH_WEIGHT;
  assert.equal(r.fraction(), PYTHON_WEIGHT / total);
  r.stage("big", "Downloading torch (6.2 GB)…");
  r.bigBytes(0);
  tick(1000);
  r.bigBytes(3e9);
  assert.equal(r.fraction(), (PYTHON_WEIGHT + 3e9) / total);
  const last = events.at(-1);
  assert.equal(last.text, "Downloading torch (6.2 GB)…");
  assert.match(last.detail, /^3\.0 GB of 6\.0 GB · 3\.0 GB\/s · less than a minute left$/);
});

test("progress: uv's milestone lines move the rest along; its line becomes the detail", () => {
  const { r, events, tick } = reporter();
  r.stage("rest", "Installing Python packages…");
  r.uvLine("Resolved 97 packages in 80ms");
  const afterResolve = r.fraction();
  tick(500);
  r.uvLine("Downloading numpy (15.0MiB)");
  r.uvLine(" Downloaded numpy");
  assert.ok(r.fraction() > afterResolve);
  tick(500);
  r.uvLine("Prepared 97 packages in 9s");
  tick(500);
  r.uvLine("Installed 97 packages in 1s");
  r.uvLine(" + numpy==2.5.5");
  assert.equal(events.at(-1).detail, "Installed 97 packages in 1s");
  r.done("finish");
  assert.equal(r.fraction(), (PYTHON_WEIGHT * 0 + REST_WEIGHT + FINISH_WEIGHT) / (PYTHON_WEIGHT + REST_WEIGHT + FINISH_WEIGHT));
});

test("progress: byte updates are throttled, stage changes are not", () => {
  const { r, events, tick } = reporter();
  r.setBigTotal(100);
  const n = events.length;
  for (let i = 1; i <= 50; i++) r.bigBytes(i);
  assert.equal(events.length, n);
  tick(250);
  r.bigBytes(60);
  assert.equal(events.length, n + 1);
  r.stage("rest", "Installing…");
  assert.equal(events.length, n + 2);
});

test("progress: resumed is passed on", () => {
  const { r, events } = reporter({ resumed: true });
  r.stage("lookup", "x");
  assert.equal(events[0].resumed, true);
});
