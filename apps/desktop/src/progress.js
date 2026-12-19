// One overall 0..1 fraction for the first-run setup (src/runtime.js's
// install), from very different signals: exact byte counts for the big
// wheels, uv's milestone lines for everything else, and fixed weights for
// the steps that report nothing. The weights are bytes, or byte-sized
// guesses, so the bar moves at roughly download speed throughout.
// No electron import; `now` is injectable for node --test.
"use strict";

// Python itself (uv's CPython download) and the venv.
const PYTHON_WEIGHT = 40e6;
// The ~95 small and medium packages uv fetches itself (spacy, numpy,
// onnxruntime, transformers, ...): about this much on every flavor.
const REST_WEIGHT = 400e6;
// Kokoro's wheel plus the smoke import.
const FINISH_WEIGHT = 20e6;

const THROTTLE_MS = 200;
const RATE_WINDOW_MS = 5000;

function formatBytes(n) {
  if (!Number.isFinite(n) || n <= 0) return "0 MB";
  if (n >= 1e9) return `${(n / 1e9).toFixed(1)} GB`;
  return `${Math.max(1, Math.round(n / 1e6))} MB`;
}

function formatDuration(s) {
  if (!Number.isFinite(s) || s <= 0) return "";
  if (s < 60) return "less than a minute left";
  const m = Math.round(s / 60);
  if (m < 60) return `about ${m} min left`;
  const h = Math.floor(m / 60);
  const rest = m % 60;
  return `about ${h} h${rest ? ` ${rest} min` : ""} left`;
}

// uv's line-oriented output, as it prints it when not on a terminal:
//   Resolved 97 packages in 82ms
//   Downloading numpy (15.0MiB)
//    Downloaded numpy
//   Prepared 97 packages in 9.1s
//   Installed 97 packages in 1.2s
const UV_SIZE = { B: 1, KiB: 1024, MiB: 1024 ** 2, GiB: 1024 ** 3 };

// `pythonWeight` / `restWeight`: for installs that aren't the whole runtime.
function createProgressReporter(
  emit,
  { resumed = false, now = Date.now, pythonWeight = PYTHON_WEIGHT, restWeight = REST_WEIGHT } = {},
) {
  let bigTotal = 0;
  let bigDone = 0;
  let pythonDone = 0;
  let restFrac = 0;
  let restBytes = 0;
  let finishDone = 0;
  let text = "";
  let detail = "";
  let lastEmit = -Infinity;
  let samples = []; // [time, bigDone] for the download rate
  const pending = new Map(); // uv "Downloading X (size)" not yet " Downloaded X"

  function fraction() {
    const total = pythonWeight + bigTotal + restWeight + FINISH_WEIGHT;
    const done = pythonDone + Math.min(bigDone, bigTotal) + restFrac * restWeight + finishDone;
    return Math.max(0, Math.min(1, done / total));
  }

  function send(force) {
    const t = now();
    if (!force && t - lastEmit < THROTTLE_MS) return;
    lastEmit = t;
    emit({ fraction: fraction(), text, detail, resumed });
  }

  function rate() {
    if (samples.length < 2) return 0;
    const [t0, b0] = samples[0];
    const [t1, b1] = samples[samples.length - 1];
    return t1 > t0 ? ((b1 - b0) * 1000) / (t1 - t0) : 0;
  }

  return {
    stage(_name, newText) {
      text = newText;
      detail = "";
      samples = [];
      send(true);
    },
    note(newText) {
      text = newText;
      send(true);
    },
    done(name) {
      if (name === "python") pythonDone = pythonWeight;
      if (name === "big") bigDone = bigTotal;
      if (name === "rest") restFrac = 1;
      if (name === "finish") {
        restFrac = 1;
        finishDone = FINISH_WEIGHT;
      }
      send(true);
    },
    setBigTotal(n) {
      bigTotal = n;
      send(true);
    },
    bigBytes(n) {
      bigDone = n;
      const t = now();
      samples.push([t, n]);
      while (samples.length > 2 && t - samples[0][0] > RATE_WINDOW_MS) samples.shift();
      const r = rate();
      const parts = [`${formatBytes(bigDone)} of ${formatBytes(bigTotal)}`];
      if (r > 0) {
        parts.push(`${formatBytes(r)}/s`);
        const left = formatDuration((bigTotal - bigDone + (1 - restFrac) * restWeight) / r);
        if (left) parts.push(left);
      }
      detail = parts.join(" · ");
      send(false);
    },
    uvLine(line) {
      const l = line.trim();
      if (!l) return;
      let m;
      if (/^Resolved \d+ package/.test(l)) restFrac = Math.max(restFrac, 0.05);
      else if ((m = /^Downloading (\S+) \(([\d.]+)(B|KiB|MiB|GiB)\)/.exec(l))) pending.set(m[1], Number(m[2]) * UV_SIZE[m[3]]);
      else if ((m = /^Downloaded (\S+)/.exec(l)) && pending.has(m[1])) {
        restBytes += pending.get(m[1]);
        pending.delete(m[1]);
        restFrac = Math.max(restFrac, Math.min(0.85, 0.05 + (0.8 * restBytes) / restWeight));
      } else if (/^Prepared \d+ package/.test(l)) restFrac = Math.max(restFrac, 0.9);
      else if (/^(Installed|Uninstalled|Audited) \d+ package/.test(l)) restFrac = Math.max(restFrac, 0.97);
      // uv's own line is the most honest "what's happening now".
      if (!/^Using Python|^ [+-] /.test(line)) detail = l;
      send(false);
    },
    flush() {
      send(true);
    },
    fraction,
  };
}

module.exports = { createProgressReporter, formatBytes, formatDuration, PYTHON_WEIGHT, REST_WEIGHT, FINISH_WEIGHT };
