// M7.0 spike orchestrator. For each test chunk and each rate:
//   1. Produce the ffmpeg `atempo` baseline exactly as
//      `derive_speed_variant`/`apply_atempo_opus` does (see lib/ffmpeg.mjs).
//   2. Produce a JS pitch-preserving time-stretch of the SAME 1.0x audio
//      (soundtouchjs / WSOLA, see lib/soundtouch-stretch.mjs).
//   3. Measure duration error and alignment drift (start/mid/end) between
//      the two, via windowed cross-correlation (lib/xcorr.mjs).
//   4. Write listenable WAVs for A/B.
//
// Run: node run.mjs
import { mkdirSync, writeFileSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { execFileSync } from "node:child_process";
import {
  ffmpegAtempoOpus,
  decodeToFloat32,
  probeDurationS,
  writeWav16,
} from "./lib/ffmpeg.mjs";
import { soundtouchStretch } from "./lib/soundtouch-stretch.mjs";
import { bestLag } from "./lib/xcorr.mjs";

const IN_DIR = "in";
const OUT_DIR = "out";
mkdirSync(OUT_DIR, { recursive: true });

const CHUNKS = ["chunk-00003", "chunk-00008", "chunk-00009", "chunk-00013"];
const RATES = [1.25, 1.5, 1.75, 2.0];

const WINDOW_MS = 100; // correlation window
const SEARCH_MS = 300; // +/- search range for lag

const results = [];

for (const chunk of CHUNKS) {
  const srcOpus = join(IN_DIR, `${chunk}.opus`);
  const sidecar = JSON.parse(readFileSync(join(IN_DIR, `${chunk}.json`), "utf-8"));
  const srcDurationS = probeDurationS(srcOpus);
  console.log(`\n=== ${chunk} (src ${srcDurationS.toFixed(3)}s, sidecar duration_s=${sidecar.duration_s}) ===`);

  // Decode the 1.0x source once at its native rate -- this is the JS
  // stretcher's input.
  const srcMono = decodeToFloat32(srcOpus);
  const sampleRate = probeSampleRateExact(srcOpus);

  for (const rate of RATES) {
    const tag = `${chunk}_${rate}x`;

    // --- 1. ffmpeg atempo baseline ---
    const ffOpus = join(OUT_DIR, `${tag}_ffmpeg.opus`);
    ffmpegAtempoOpus(srcOpus, rate, ffOpus);
    const ffDurationS = probeDurationS(ffOpus);
    const ffMono = decodeToFloat32(ffOpus, sampleRate);

    // --- 2. JS soundtouchjs stretch of the SAME 1.0x audio ---
    const t0 = performance.now();
    const jsMono = soundtouchStretch(srcMono, rate);
    const stretchMs = performance.now() - t0;
    const jsDurationS = jsMono.length / sampleRate;

    // --- listenable WAVs ---
    writeWav16(join(OUT_DIR, `${tag}_ffmpeg.wav`), ffMono, sampleRate);
    writeWav16(join(OUT_DIR, `${tag}_js.wav`), jsMono, sampleRate);

    // --- 3. duration error ---
    const idealDurationS = srcDurationS / rate;
    const jsErrMs = (jsDurationS - idealDurationS) * 1000;
    const ffErrMs = (ffDurationS - idealDurationS) * 1000;

    // --- 4. alignment drift: start/middle/end, ffmpeg output as ground truth ---
    const windowSamples = Math.round((WINDOW_MS / 1000) * sampleRate);
    const searchSamples = Math.round((SEARCH_MS / 1000) * sampleRate);
    const refLen = ffMono.length;
    const positions = {
      start: Math.round(refLen * 0.10),
      middle: Math.round(refLen * 0.50),
      end: Math.round(refLen * 0.90),
    };
    const drift = {};
    for (const [label, center] of Object.entries(positions)) {
      const r = bestLag(ffMono, jsMono, center, windowSamples, searchSamples);
      drift[label] = r
        ? { lagMs: (r.lagSamples / sampleRate) * 1000, correlation: r.correlation }
        : null;
    }

    const row = {
      chunk,
      rate,
      sampleRate,
      srcDurationS,
      idealDurationS,
      ffDurationS,
      jsDurationS,
      ffErrMs,
      jsErrMs,
      drift,
      stretchMs,
    };
    results.push(row);

    console.log(
      `  ${rate}x: ideal=${idealDurationS.toFixed(3)}s ff=${ffDurationS.toFixed(3)}s(${ffErrMs.toFixed(1)}ms) js=${jsDurationS.toFixed(3)}s(${jsErrMs.toFixed(1)}ms) ` +
        `drift[start/mid/end]ms=${drift.start ? drift.start.lagMs.toFixed(1) : "NA"}/${drift.middle ? drift.middle.lagMs.toFixed(1) : "NA"}/${drift.end ? drift.end.lagMs.toFixed(1) : "NA"} ` +
        `(corr ${drift.start?.correlation.toFixed(2)}/${drift.middle?.correlation.toFixed(2)}/${drift.end?.correlation.toFixed(2)}) js_stretch_time=${stretchMs.toFixed(0)}ms`
    );
  }
}

writeFileSync(join(OUT_DIR, "results.json"), JSON.stringify(results, null, 2));
console.log(`\nWrote ${join(OUT_DIR, "results.json")}`);

// -- helper: exact sample rate via ffprobe (opus always decodes at 48000 by
// spec regardless of encoder -ar, so this mostly documents that fact) --
function probeSampleRateExact(path) {
  const out = execFileSync("ffprobe", [
    "-v", "error",
    "-select_streams", "a:0",
    "-show_entries", "stream=sample_rate",
    "-of", "default=noprint_wrappers=1:nokey=1",
    path,
  ]);
  return parseInt(out.toString().trim(), 10);
}
