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
// Less than this says nothing about the speed yet.
const RATE_MIN_MS = 2000;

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
// `afterBytes`: what the same bar still has to download once this is done (the
// models), so it doesn't end near 100% with hundreds of MB to go.
function createProgressReporter(
  emit,
  { resumed = false, now = Date.now, pythonWeight = PYTHON_WEIGHT, restWeight = REST_WEIGHT, afterBytes = 0 } = {},
) {
  let bigTotal = 0;
  let bigDone = 0;
  let pythonDone = 0;
  let restFrac = 0;
  let restBytes = 0;
  let restTotal = 0; // of the packages uv has named so far
  let restSince = 0; // when it named the first
  let restWritten = 0; // 0..1, from written()
  let finishDone = 0;
  let text = "";
  let detail = "";
  let lastEmit = -Infinity;
  let samples = []; // [time, bigDone] for the download rate
  const pending = new Map(); // uv "Downloading X (size)" not yet " Downloaded X"

  function fraction() {
    const total = pythonWeight + bigTotal + restWeight + FINISH_WEIGHT + afterBytes;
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
    return t1 - t0 >= RATE_MIN_MS ? ((b1 - b0) * 1000) / (t1 - t0) : 0;
  }

  // uv names a package only once it is whole, and the big ones finish last:
  // in between, what it has written says how far it is.
  function restGot() {
    return Math.max(restBytes, restTotal * Math.min(0.95, restWritten));
  }
  function moveRest() {
    // Resumed: only what is still missing is named, and that is all there is.
    restFrac = Math.max(restFrac, Math.min(0.85, 0.05 + (0.8 * restGot()) / (resumed ? restTotal : Math.max(restTotal, restWeight))));
  }

  // How much of the packages is in, not which one just came: nobody waiting
  // knows what "Downloaded blis" means. The time left once there is enough to
  // go by.
  function restDetail() {
    if (!restTotal || restFrac >= 0.9) return "";
    const got = restGot();
    const parts = [`${formatBytes(got)} of ${formatBytes(restTotal)}`];
    const s = (now() - restSince) / 1000;
    if (s >= 5 && got >= restTotal / 10) {
      const left = formatDuration((restTotal - got + afterBytes) / (got / s));
      if (left) parts.push(left);
    }
    return parts.join(" · ");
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
        const left = formatDuration((bigTotal - bigDone + (1 - restFrac) * restWeight + afterBytes) / r);
        if (left) parts.push(left);
      }
      detail = parts.join(" · ");
      send(false);
    },
    uvLine(line) {
      const l = line.trim();
      if (!l) return;
      let m;
      if (/^Resolved \d+ package/.test(l)) {
        restFrac = Math.max(restFrac, 0.05);
        text = "Downloading Python packages…";
      } else if ((m = /^Downloading (\S+) \(([\d.]+)(B|KiB|MiB|GiB)\)/.exec(l))) {
        const size = Number(m[2]) * UV_SIZE[m[3]];
        if (!restTotal) restSince = now();
        restTotal += size;
        pending.set(m[1], size);
      }
      else if ((m = /^Downloaded (\S+)/.exec(l)) && pending.has(m[1])) {
        restBytes += pending.get(m[1]);
        pending.delete(m[1]);
        moveRest();
      } else if (/^Prepared \d+ package/.test(l)) {
        restFrac = Math.max(restFrac, 0.9);
        text = "Installing Python packages…";
      } else if (/^(Installed|Uninstalled|Audited) \d+ package/.test(l)) restFrac = Math.max(restFrac, 0.97);
      detail = restDetail();
      send(false);
    },
    /** 0..1: how much of what the packages come to on disk is written. */
    written(part) {
      if (!restTotal || restFrac >= 0.9) return;
      restWritten = Math.max(restWritten, part);
      moveRest();
      detail = restDetail();
      send(false);
    },
    flush() {
      send(true);
    },
    fraction,
  };
}

module.exports = { createProgressReporter, formatBytes, formatDuration, PYTHON_WEIGHT, REST_WEIGHT, FINISH_WEIGHT };
