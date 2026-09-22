import { describe, expect, it } from "vitest";
import { scaleWordTimings, stretch } from "./timeStretch";
import type { WordTiming } from "../api/types";

/**
 * These tests deliberately do NOT read `data/docs/` -- that directory is
 * gitignored and `scripts/remote.sh --sync` (which mirrors the working
 * tree to arch-server, respecting `.gitignore`) never puts it there, so a
 * test that reads it passes on a laptop and fails on the server that
 * actually runs the suite.
 *
 * Instead: synthetic signals with exactly known event positions. A click
 * (or, here, a short broadband "marker" burst) stamped at input sample
 * index `i` has ground truth we chose, not ground truth borrowed from a
 * second imperfect stretcher (contrast the M7.0 spike, which only had
 * ffmpeg's own `atempo` output to compare against -- its drift numbers are
 * therefore relative to another approximation, not absolute). Finding that
 * marker in the stretched output and comparing its position to `t / rate`
 * is a real linearity measurement: does an event at input time `t` land at
 * output time `t / rate`, not just "is the output the length we trimmed it
 * to" (see `stretch`'s docstring on why that alone would be circular).
 */

// ---- deterministic PRNG (mulberry32) so the synthetic signal and its test
// results are exactly reproducible, no reliance on Math.random --------------
function mulberry32(seed: number): () => number {
  let s = seed | 0;
  return () => {
    s = (s + 0x6d2b79f5) | 0;
    let t = Math.imul(s ^ (s >>> 15), 1 | s);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

// This app's audio is 48kHz (Opus always decodes at 48kHz regardless of
// what an engine synthesized natively -- see `stretch`'s docstring), and
// that is what M8.2's `Prefetcher` will actually pass as `sampleRate`. An
// earlier version of this test used 24000 here, which does not describe
// production behavior; every number below is measured at the real rate.
const SAMPLE_RATE = 48000;
const DURATION_S = 10;
const RATES = [1.25, 1.5, 1.75, 2.0];

// Marker times spanning the whole signal, densely spaced (every 0.25s from
// 0.3s to 9.7s -- 38 markers) and bucketed into start/middle/end thirds
// below. A single marker's matched-filter lock is a coin flip in practice
// (see RELIABLE_CORRELATION below): WSOLA's overlap-add crossfade can
// genuinely reshape whatever isolated content lands in a splice boundary,
// independent of that content's amplitude/SNR (verified: raising marker
// amplitude ~1.9x barely moved the higher-rate lock percentage in
// exploratory measurement -- this is a structural property of block-based
// WSOLA, not a detector weakness fixable by a louder marker). With only
// ~10 sparse markers roughly half failed to lock reliably, leaving some
// start/middle/end buckets resting on 0-2 measurements -- too thin to
// trust as a headline number. Density fixes this without gaming the
// measurement: each third of the signal below ends up with a double-digit
// count of *reliable* locks, so the reported max drift per bucket reflects
// real statistical coverage rather than luck.
const CLICK_TIMES_S: number[] = [];
for (let t = 0.3; t <= 9.7 + 1e-9; t += 0.25) CLICK_TIMES_S.push(Math.round(t * 100) / 100);
const CLICK_DUR_S = 0.006;
const CLICK_LEN = Math.round(CLICK_DUR_S * SAMPLE_RATE);

// A marker is only trusted as "found" (not a spurious lock onto background
// content) above this correlation -- same threshold and reasoning as the
// spike's `xcorr.mjs` (a lock below this is a weak read, not evidence of
// either accurate or drifted timing; see the spike's own discussion of its
// one 227ms/corr-0.42 outlier).
const RELIABLE_CORRELATION = 0.6;
// How far to search for a marker around its ideal position. Generous
// relative to the ~25-37ms measured worst case below, tight relative to
// marker spacing (250ms even at rate 2), so it can't lock onto a neighbor.
const SEARCH_MS = 80;
// Drift budget for a *reliably* (correlation >= RELIABLE_CORRELATION)
// located marker. Measured worst case across rates/buckets at the real
// 48kHz sample rate tops out around 37ms (see the per-rate test, which
// logs the actual numbers each run) -- roughly in line with the spike's
// reported 25.4ms worst case. 55ms gives ~1.5x headroom over that
// measured worst case: enough that legitimate run-to-run variation won't
// flake, but tight enough that a regression toward "twice as bad" (the
// kind the missing-sampleRate-correction bug caused at 24kHz) gets caught
// rather than silently passing under a 70ms+ ceiling. Comfortably under a
// third of a typical 200-400ms word either way.
const DRIFT_TOLERANCE_MS = 55;
// Each start/middle/end third of the signal must produce at least this
// many reliable locks, or the bucket's drift number isn't trustworthy
// enough to assert on.
const MIN_RELIABLE_PER_BUCKET = 3;

/**
 * A continuous, speech-like synthetic mono signal: a wavering harmonic
 * tone plus broadband hiss, kept at non-trivial energy throughout (unlike
 * a click train stamped onto near-silence, this gives `soundtouchjs`'s
 * frame-alignment search real content to lock onto everywhere, closer to
 * what it sees with actual speech) with short broadband "marker" bursts
 * stamped at exactly `CLICK_TIMES_S`. Returns the signal and the isolated
 * marker template used to both stamp and later detect them.
 */
function buildClickSignal(): { signal: Float32Array; template: Float32Array } {
  const n = Math.round(SAMPLE_RATE * DURATION_S);
  const bg = mulberry32(1234);
  const signal = new Float32Array(n);
  let phase = 0;
  for (let i = 0; i < n; i++) {
    const f = 140 + 40 * Math.sin((2 * Math.PI * 0.7 * i) / SAMPLE_RATE); // wavering "pitch"
    phase += (2 * Math.PI * f) / SAMPLE_RATE;
    const voiced = 0.16 * Math.sin(phase) + 0.045 * Math.sin(2 * phase) + 0.025 * Math.sin(3 * phase);
    const hiss = (bg() - 0.5) * 0.04;
    signal[i] = voiced + hiss;
  }

  const clickRng = mulberry32(777);
  const template = new Float32Array(CLICK_LEN);
  for (let i = 0; i < CLICK_LEN; i++) {
    const env = 0.5 - 0.5 * Math.cos((2 * Math.PI * i) / CLICK_LEN); // Hann
    template[i] = env * (clickRng() * 2 - 1); // broadband, not periodic -- no tonal ambiguity
  }
  for (const t of CLICK_TIMES_S) {
    const center = Math.round(t * SAMPLE_RATE);
    const start = center - Math.floor(CLICK_LEN / 2);
    for (let i = 0; i < CLICK_LEN; i++) {
      const idx = start + i;
      if (idx < 0 || idx >= signal.length) continue;
      signal[idx] += 0.75 * template[i];
    }
  }

  // Defensive normalization so the "no clipping" assertion is guaranteed by
  // construction, not by hand-tuned amplitude constants above.
  let maxAbs = 0;
  for (let i = 0; i < signal.length; i++) maxAbs = Math.max(maxAbs, Math.abs(signal[i]));
  if (maxAbs > 0.95) {
    const scale = 0.95 / maxAbs;
    for (let i = 0; i < signal.length; i++) signal[i] *= scale;
  }

  return { signal, template };
}

function pearson(a: Float32Array, aOff: number, b: Float32Array, bOff: number, n: number): number {
  let sa = 0;
  let sb = 0;
  for (let i = 0; i < n; i++) {
    sa += a[aOff + i];
    sb += b[bOff + i];
  }
  const ma = sa / n;
  const mb = sb / n;
  let num = 0;
  let da = 0;
  let db = 0;
  for (let i = 0; i < n; i++) {
    const x = a[aOff + i] - ma;
    const y = b[bOff + i] - mb;
    num += x * y;
    da += x * x;
    db += y * y;
  }
  const den = Math.sqrt(da * db);
  return den < 1e-9 ? 0 : num / den;
}

/** Matched-filter search: within +/- `searchSamples` of `idealCenterIdx`,
 * find the lag where `template` best correlates with `output` -- i.e.
 * "where did this exact, known event actually land." */
function detectClick(
  output: Float32Array,
  template: Float32Array,
  idealCenterIdx: number,
  searchSamples: number,
): { centerIdx: number; correlation: number } {
  const half = Math.floor(template.length / 2);
  let best = -Infinity;
  let bestStart = idealCenterIdx - half;
  for (let d = -searchSamples; d <= searchSamples; d++) {
    const start = idealCenterIdx - half + d;
    if (start < 0 || start + template.length > output.length) continue;
    const corr = pearson(template, 0, output, start, template.length);
    if (corr > best) {
      best = corr;
      bestStart = start;
    }
  }
  return { centerIdx: bestStart + half, correlation: best };
}

interface DriftMeasurement {
  tS: number;
  driftMs: number;
  correlation: number;
}

function measureDrift(output: Float32Array, template: Float32Array, rate: number): DriftMeasurement[] {
  const searchSamples = Math.round((SEARCH_MS / 1000) * SAMPLE_RATE);
  return CLICK_TIMES_S.map((t) => {
    const idealIdx = Math.round((t * SAMPLE_RATE) / rate);
    const { centerIdx, correlation } = detectClick(output, template, idealIdx, searchSamples);
    const driftMs = ((centerIdx - idealIdx) / SAMPLE_RATE) * 1000;
    return { tS: t, driftMs, correlation };
  });
}

describe("stretch", () => {
  it("rate 1 is an exact passthrough (same data, no resampling artifacts)", () => {
    const { signal } = buildClickSignal();
    const channels = [signal];
    const out = stretch(channels, SAMPLE_RATE, 1);
    expect(out[0]).toBe(channels[0]); // identical reference, not just equal values
  });

  it.each(RATES)("output length is inputLength / rate at rate %s", (rate) => {
    const { signal } = buildClickSignal();
    const [out] = stretch([signal], SAMPLE_RATE, rate);
    expect(out.length).toBe(Math.round(signal.length / rate));
  });

  it.each(RATES)(
    "known events land within tolerance of t/rate at rate %s, measured separately at the start/middle/end thirds of the signal (content-based, not a length check)",
    (rate) => {
      const { signal, template } = buildClickSignal();
      const [out] = stretch([signal], SAMPLE_RATE, rate);
      const drifts = measureDrift(out, template, rate);
      const reliable = drifts.filter((d) => d.correlation >= RELIABLE_CORRELATION);

      const thirdS = DURATION_S / 3;
      const buckets = [
        { label: "start", lo: 0, hi: thirdS },
        { label: "middle", lo: thirdS, hi: 2 * thirdS },
        { label: "end", lo: 2 * thirdS, hi: DURATION_S }, // the one that matters: where drift would accumulate
      ];

      let overallMax = 0;
      for (const { label, lo, hi } of buckets) {
        const inBucket = reliable.filter((d) => d.tS >= lo && d.tS < hi);
        // eslint-disable-next-line no-console
        console.log(
          `[timeStretch] rate=${rate} bucket=${label} reliable=${inBucket.length} ` +
            `driftMs=[${inBucket.map((d) => d.driftMs.toFixed(1)).join(", ")}]`,
        );
        // Fewer than MIN_RELIABLE_PER_BUCKET reliable locks means this
        // bucket's number isn't trustworthy enough to assert on -- fail
        // loudly instead of silently skipping, so a detector regression
        // (not just a stretch regression) can't hide.
        expect(inBucket.length).toBeGreaterThanOrEqual(MIN_RELIABLE_PER_BUCKET);
        const bucketMax = Math.max(...inBucket.map((d) => Math.abs(d.driftMs)));
        overallMax = Math.max(overallMax, bucketMax);
        expect(bucketMax).toBeLessThanOrEqual(DRIFT_TOLERANCE_MS);
      }
      // eslint-disable-next-line no-console
      console.log(
        `[timeStretch] rate=${rate} maxReliableDriftMs=${overallMax.toFixed(2)} ` +
          `(${reliable.length}/${drifts.length} of all probes reliable, corr>=${RELIABLE_CORRELATION})`,
      );
    },
  );

  it("drift does not grow monotonically toward the end of the signal (oscillates, doesn't accumulate)", () => {
    const { signal, template } = buildClickSignal();
    const rate = 1.5;
    const [out] = stretch([signal], SAMPLE_RATE, rate);
    const reliable = measureDrift(out, template, rate).filter((d) => d.correlation >= RELIABLE_CORRELATION);
    expect(reliable.length).toBeGreaterThanOrEqual(4); // need enough points for "does it trend" to mean anything

    const absDrifts = reliable.map((d) => Math.abs(d.driftMs));
    const isNondecreasing = absDrifts.every((v, i) => i === 0 || v >= absDrifts[i - 1]);
    // eslint-disable-next-line no-console
    console.log(`[timeStretch] rate=${rate} ordered |drift|ms: ${absDrifts.map((v) => v.toFixed(1)).join(", ")}`);
    expect(isNondecreasing).toBe(false);
  });

  it("preserves channel count for stereo input and keeps channels the same length", () => {
    const { signal } = buildClickSignal();
    const left = signal;
    const right = signal.map((v, i) => v * 0.8 + Math.sin(i / 37) * 0.01); // a distinct-but-related right channel
    const out = stretch([left, Float32Array.from(right)], SAMPLE_RATE, 1.5);
    expect(out.length).toBe(2);
    expect(out[0].length).toBe(out[1].length);
    expect(out[0].length).toBe(Math.round(signal.length / 1.5));
  });

  it("introduces no NaN/Inf and no clipping beyond the source signal's own peak", () => {
    const { signal } = buildClickSignal();
    let sourceMaxAbs = 0;
    for (let i = 0; i < signal.length; i++) sourceMaxAbs = Math.max(sourceMaxAbs, Math.abs(signal[i]));

    for (const rate of RATES) {
      const [out] = stretch([signal], SAMPLE_RATE, rate);
      let maxAbs = 0;
      for (let i = 0; i < out.length; i++) {
        expect(Number.isFinite(out[i])).toBe(true);
        maxAbs = Math.max(maxAbs, Math.abs(out[i]));
      }
      // Overlap-add crossfades can't exceed the amplitude envelope of the
      // inputs it's blending; a small margin covers floating-point noise.
      expect(maxAbs).toBeLessThanOrEqual(sourceMaxAbs + 0.05);
    }
  });

  it("does not silently drop a short signal's tail (the flush/trim regression the M7.0 spike fixed)", () => {
    // soundtouchjs's FIFO only flushes once it holds a full 8192*2-frame
    // block (~341ms at 48kHz); a signal shorter than that block is exactly
    // the case where a naive drain (no flush padding) would previously
    // return empty or truncated output. ~300ms is comfortably under it.
    const n = Math.round(SAMPLE_RATE * 0.3);
    const rng = mulberry32(42);
    const signal = new Float32Array(n);
    for (let i = 0; i < n; i++) signal[i] = (rng() - 0.5) * 0.5;

    const rate = 1.5;
    const [out] = stretch([signal], SAMPLE_RATE, rate);
    const idealLen = Math.round(n / rate);
    expect(out.length).toBe(idealLen);

    const rms = (buf: Float32Array) => Math.sqrt(buf.reduce((s, v) => s + v * v, 0) / buf.length);
    const inputRms = rms(signal);
    const outputRms = rms(out);
    // A dropped tail would show up as nearly-silent output; a genuinely
    // stretched signal keeps comparable energy.
    expect(outputRms).toBeGreaterThan(inputRms * 0.3);
    expect(outputRms).toBeLessThan(inputRms * 3);
  });

  it("throws on an unsupported channel count instead of silently misbehaving", () => {
    const { signal } = buildClickSignal();
    expect(() => stretch([signal, signal, signal], SAMPLE_RATE, 1.5)).toThrow();
  });

  it("reports the per-call stretch cost for a ~10s chunk (desktop baseline for M8.4's phone comparison)", () => {
    const { signal } = buildClickSignal();
    const t0 = performance.now();
    stretch([signal], SAMPLE_RATE, 1.5);
    const elapsedMs = performance.now() - t0;
    // eslint-disable-next-line no-console
    console.log(`[timeStretch] stretch() cost for a ${DURATION_S}s mono chunk at 1.5x: ${elapsedMs.toFixed(2)}ms`);
    // Generous ceiling -- this is a reported measurement for M8.4, not a
    // tuned perf budget; it only guards against a gross regression (e.g.
    // an infinite loop or O(n^2) blowup).
    expect(elapsedMs).toBeLessThan(2000);
  });
});

describe("scaleWordTimings", () => {
  const words: WordTiming[] = [
    { w: "hello", s: 0.2, e: 0.6, char_start: 0, char_end: 5 },
    { w: "world", s: 0.8, e: 1.4, char_start: 6, char_end: 11 },
  ];

  it("divides s/e by rate and leaves char offsets untouched", () => {
    const scaled = scaleWordTimings(words, 1.5);
    expect(scaled).toEqual([
      { w: "hello", s: 0.2 / 1.5, e: 0.6 / 1.5, char_start: 0, char_end: 5 },
      { w: "world", s: 0.8 / 1.5, e: 1.4 / 1.5, char_start: 6, char_end: 11 },
    ]);
  });

  it("rate 1 returns the same array reference (no allocation on the default-speed path)", () => {
    expect(scaleWordTimings(words, 1)).toBe(words);
  });

  it("does not mutate the input array", () => {
    const original = JSON.parse(JSON.stringify(words));
    scaleWordTimings(words, 2);
    expect(words).toEqual(original);
  });
});
