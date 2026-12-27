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
  tick(2000);
  r.bigBytes(3e9);
  assert.equal(r.fraction(), (PYTHON_WEIGHT + 3e9) / total);
  const last = events.at(-1);
  assert.equal(last.text, "Downloading torch (6.2 GB)…");
  assert.match(last.detail, /^3\.0 GB of 6\.0 GB · 1\.5 GB\/s · less than a minute left$/);
});

test("progress: uv's milestone lines move the rest along; the detail says how much is in", () => {
  const { r, events, tick } = reporter();
  r.stage("rest", "Installing Python packages…");
  r.uvLine("Resolved 97 packages in 80ms");
  const afterResolve = r.fraction();
  tick(500);
  r.uvLine("Downloading numpy (15.0MiB)");
  tick(500);
  r.uvLine(" Downloaded numpy");
  assert.ok(r.fraction() > afterResolve);
  assert.equal(events.at(-1).detail, "16 MB of 16 MB");
  tick(500);
  r.uvLine("Prepared 97 packages in 9s");
  tick(500);
  r.uvLine("Installed 97 packages in 1s");
  r.uvLine(" + numpy==2.5.5");
  assert.equal(events.at(-1).detail, "", "nothing left to download");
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

test("progress: the packages' time left, once there is enough to go by", () => {
  const { r, events, tick } = reporter({ restWeight: 100e6, afterBytes: 90 * 1024 ** 2 });
  r.uvLine("Downloading a (10.0MiB)");
  r.uvLine("Downloading b (90.0MiB)");
  tick(1000);
  r.uvLine(" Downloaded a");
  assert.equal(events.at(-1).detail, "10 MB of 105 MB", "too soon to tell");
  tick(9000);
  r.uvLine("   Building docopt==0.6.2");
  // 10 MiB in 10 s, and 90 + 90 MiB to go.
  assert.equal(events.at(-1).detail, "10 MB of 105 MB · about 3 min left");
});

test("progress: what comes after the install has its part of the bar", () => {
  const { r } = reporter({ restWeight: 220e6, afterBytes: 450e6 });
  for (const s of ["python", "big", "rest", "finish"]) r.done(s);
  assert.ok(r.fraction() > 0.35 && r.fraction() < 0.4, String(r.fraction()));
});

test("progress: no speed or time left from the first moment of a download", () => {
  const { r, events, tick } = reporter();
  r.setBigTotal(450e6);
  r.stage("big", "Downloading…");
  r.bigBytes(0);
  tick(500);
  r.bigBytes(20);
  assert.equal(events.at(-1).detail, "1 MB of 450 MB");
});

test("progress: between two finished packages, what uv has written moves the bar", () => {
  const { r, events, tick } = reporter({ restWeight: 100e6 });
  r.stage("rest", "Looking up Python packages…");
  r.written(0.3);
  assert.equal(events.at(-1).detail, "", "nothing named yet");
  r.uvLine("Resolved 9 packages in 1s");
  r.uvLine("Downloading a (10.0MiB)");
  r.uvLine("Downloading b (90.0MiB)");
  tick(1000);
  r.uvLine(" Downloaded a");
  const before = r.fraction();
  tick(1000);
  r.written(0.5);
  assert.equal(events.at(-1).text, "Downloading Python packages…");
  assert.equal(events.at(-1).detail, "52 MB of 105 MB");
  assert.ok(r.fraction() > before);
  tick(1000);
  r.written(3);
  assert.equal(events.at(-1).detail, "100 MB of 105 MB", "never done before uv says so");
});
