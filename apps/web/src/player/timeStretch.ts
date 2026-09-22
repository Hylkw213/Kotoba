/**
 * Pure, pitch-preserving time-stretch core for client-side playback speed
 * (M8.1). Two pure functions, no Web Audio API, no DOM:
 *
 *   - `stretch`: WSOLA time-stretch of decoded PCM, via `soundtouchjs`.
 *   - `scaleWordTimings`: rescales word timings to match.
 *
 * Both operate on plain `Float32Array`s so this is mechanically movable
 * into a Worker later (M8.5, if the phone needs it) -- nothing here closes
 * over anything browser-specific, per the "pure core + thin shell" style
 * (see `apps/web/src/lib/panelResize.ts`, `apps/web/src/player/needChunk.ts`).
 * The actual call site is M8.2 (`Prefetcher`'s decode step) -- this file
 * has no integration and is not imported anywhere yet.
 */
import { SimpleFilter, SoundTouch, WebAudioBufferSource, type SoundTouchAudioBufferLike } from "soundtouchjs";
import type { WordTiming } from "../api/types";

/**
 * `soundtouchjs`'s `FilterSupport.fillOutputBuffer` only calls
 * `pipe.process()` once its internal input FIFO holds a full `8192*2`-frame
 * block (see `node_modules/soundtouchjs/dist/soundtouch.js`). Driven
 * "batch" style -- feed a whole buffer, drain until `extract()` returns 0 --
 * the LAST partial block (up to ~340ms at 48kHz) never crosses that
 * threshold and is silently dropped, never processed, never emitted.
 *
 * This is the exact bug the M7.0 spike found and fixed
 * (`spikes/clientside-speed/lib/soundtouch-stretch.mjs`, commit `38aa2ab`)
 * -- carried over here rather than rediscovered. Fix: pad the input with
 * one full block of trailing silence so the real tail is forced through
 * `process()`, then trim the output back to the tempo-ideal sample count
 * (the padding only ever contributes near-silence at the very end, so
 * trimming it away doesn't discard real content).
 */
const FLUSH_PAD_FRAMES = 8192 * 2 * 4;

/** Frames pulled from `SimpleFilter.extract()` per iteration. Arbitrary --
 * just a batch size for draining the FIFO; doesn't affect output. */
const EXTRACT_HOP_FRAMES = 4096;

/**
 * Pitch-preserving time-stretch of `channels` (one `Float32Array` per audio
 * channel, all the same length) to `rate`× the original speed.
 *
 * `rate === 1` is an exact passthrough: the input arrays are returned
 * unchanged (same references), not run through the stretcher at all -- no
 * resampling artifacts, no float rounding, no cost.
 *
 * Output length is `Math.round(inputLength / rate)` per channel (the
 * tempo-ideal sample count).
 *
 * `sampleRate` is load-bearing, not decorative: `soundtouchjs`'s `Stretch`
 * pipeline hardcodes a 44100Hz assumption at construction with no
 * constructor override and no setter on `SoundTouch` itself (see
 * `soundtouchjs.d.ts`). Left uncorrected, its analysis window/overlap
 * lengths -- computed in *samples* from that assumed rate -- represent the
 * wrong real-world duration for audio at any other rate.
 *
 * This app's audio is **48kHz, not 24kHz**: engines may synthesize
 * natively at a lower rate (e.g. Kokoro at 24kHz), but Opus always decodes
 * at 48kHz regardless of its native encode rate, so by the time a chunk is
 * an `.opus` file -- and certainly by the time `decodeAudioData` hands
 * `Prefetcher` an `AudioBuffer` in M8.2 -- it's 48kHz (confirmed via
 * `ffprobe` on a real chunk and via the spike's own `out/results.json`,
 * which records `sampleRate: 48000` for all 16 of its runs). At 48kHz the
 * hardcoded-44100 mismatch is a comparatively small 48000/44100 = 1.088x
 * (an "8ms" overlap window is really ~8.7ms), not the ~1.84x it would be
 * at 24kHz -- correcting it is still the right thing to do (the parameter
 * should always carry the real sample rate on principle, and there's no
 * guarantee every future engine/browser combination stays this close to
 * 44100), but its *measured* effect at the sample rate this app actually
 * uses is modest: on a synthetic marker-train test signal (see
 * `timeStretch.test.ts`), worst reliable (correlation >= 0.6) drift at
 * 1.5x measured ~21-29ms corrected vs. ~22ms uncorrected -- within the
 * run-to-run noise of the measurement itself, not a clear win the way the
 * (mistaken) 24kHz calculation implied. Kept anyway, and `sampleRate`
 * stays a real parameter rather than being dropped.
 */
export function stretch(channels: Float32Array[], sampleRate: number, rate: number): Float32Array[] {
  if (channels.length === 0) return channels;
  if (!(rate > 0) || !Number.isFinite(rate)) {
    throw new Error(`stretch: rate must be a finite number > 0, got ${rate}`);
  }
  if (rate === 1) return channels;
  if (channels.length > 2) {
    throw new Error(`stretch: only mono or stereo input is supported, got ${channels.length} channels`);
  }

  const inputLength = channels[0].length;
  const idealFrames = Math.round(inputLength / rate);
  if (inputLength === 0) return channels.map(() => new Float32Array(0));

  const padded = channels.map((ch) => {
    const out = new Float32Array(ch.length + FLUSH_PAD_FRAMES);
    out.set(ch, 0);
    return out;
  });
  // `WebAudioBufferSource` only needs `numberOfChannels`/`getChannelData()`
  // from an `AudioBuffer` -- faked here so this runs without a real
  // `AudioBuffer`/`AudioContext` (no DOM), exactly like the spike did in
  // plain Node. It always interleaves its output as stereo (duplicating a
  // mono channel into both slots when `numberOfChannels === 1`), so 1- and
  // 2-channel input both flow through the same path.
  const fakeBuffer: SoundTouchAudioBufferLike = {
    numberOfChannels: padded.length,
    length: padded[0].length,
    getChannelData: (i) => padded[i],
  };

  const source = new WebAudioBufferSource(fakeBuffer);
  const soundTouch = new SoundTouch();
  soundTouch.tempo = rate;
  soundTouch.pitch = 1.0; // pitch-preserving: only tempo changes
  // Correct the hardcoded-44100Hz assumption (see docstring above) for the
  // real sample rate. 0/0 for sequenceMs/seekWindowMs keeps the library's
  // own tempo-dependent auto calculation; 8 matches its DEFAULT_OVERLAP_MS.
  // This call ends by reapplying `.tempo` internally, so it's safe to run
  // after the `soundTouch.tempo = rate` above.
  soundTouch.stretch.setParameters(sampleRate, 0, 0, 8);
  const filter = new SimpleFilter(source, soundTouch);

  const interleaved = new Float32Array(EXTRACT_HOP_FRAMES * 2);
  const leftParts: Float32Array[] = [];
  const rightParts: Float32Array[] = [];
  let framesExtracted: number;
  // eslint-disable-next-line no-cond-assign
  while ((framesExtracted = filter.extract(interleaved, EXTRACT_HOP_FRAMES)) > 0) {
    const left = new Float32Array(framesExtracted);
    const right = new Float32Array(framesExtracted);
    for (let i = 0; i < framesExtracted; i++) {
      left[i] = interleaved[i * 2];
      right[i] = interleaved[i * 2 + 1];
    }
    leftParts.push(left);
    rightParts.push(right);
  }

  const concat = (parts: Float32Array[]): Float32Array => {
    const total = parts.reduce((sum, p) => sum + p.length, 0);
    const out = new Float32Array(total);
    let offset = 0;
    for (const part of parts) {
      out.set(part, offset);
      offset += part.length;
    }
    return out;
  };

  const left = concat(leftParts).slice(0, idealFrames);
  if (channels.length === 1) return [left];
  const right = concat(rightParts).slice(0, idealFrames);
  return [left, right];
}

/**
 * Rescales word timings to match a `stretch`ed buffer: `s`/`e` (seconds,
 * in-chunk) divide by `rate`, exactly mirroring the server's
 * `derive_speed_variant` (`apps/api/app/services/audio_store.py:407-409`)
 * so the two stay interchangeable. `char_start`/`char_end` are text
 * offsets, not time, and are left untouched.
 *
 * `rate === 1` returns `words` unchanged (same reference) -- consistent
 * with `stretch`'s passthrough and avoids an allocation on the hot,
 * default-speed path.
 */
export function scaleWordTimings(words: WordTiming[], rate: number): WordTiming[] {
  if (rate === 1) return words;
  return words.map((w) => ({ ...w, s: w.s / rate, e: w.e / rate }));
}
