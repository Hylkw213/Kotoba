# M7.0 -- client-side speed spike: FINDINGS

**Verdict: GREEN.** Client-side pitch-preserving time-stretch (WSOLA via
`soundtouchjs`) reproduces the server's `ffmpeg atempo` output duration to
within a few milliseconds, and reliably-measured audio alignment drift
between the two never exceeds **~25ms** anywhere in 4 real chunks x 4 rates
(16 combinations, 48 start/mid/end probes) -- about 6-13% of a single word
(200-400ms). That's well inside "same word," nowhere near "wrong word."

This is a throwaway spike per the M7.0 brief. Nothing outside
`spikes/clientside-speed/` was touched.

## How this was built

- `in/` -- 4 real 1.0x chunks copied from
  `data/docs/doc-973902d14f26/audio/kokoro/af_heart/1.0/`: `chunk-00003`
  (3.6s, short), `chunk-00008` (7.2s), `chunk-00009` (11.9s), `chunk-00013`
  (17.9s, longest available). Picked for a spread of lengths, not just the
  longest one.
- `lib/ffmpeg.mjs` -- reproduces `apply_atempo_opus`/`_atempo_factors` from
  `apps/api/app/services/audio_store.py:121-147` exactly (same filter
  chain construction, same encode settings: `libopus 48k mono`, encoder
  input resampled to 24kHz). All four spike rates (1.25/1.5/1.75/2.0) are
  inside atempo's native [0.5, 2.0] range so this is always a single
  `atempo=<rate>` filter, not a chain -- this is the **ground truth**
  baseline every chunk/rate combo is measured against.
- `lib/soundtouch-stretch.mjs` -- runs **soundtouchjs** (a maintained JS
  port of the SoundTouch WSOLA algorithm; vendored via a throwaway
  `spikes/clientside-speed/package.json` + `npm install`, not added to
  `apps/web/package.json`) over the raw 1.0x PCM, tempo-only (pitch held
  at 1.0), entirely in Node -- no AudioContext needed, `WebAudioBufferSource`
  only requires an object with `numberOfChannels`/`getChannelData()`.
- `run.mjs` -- orchestrates: decode 1.0x source -> ffmpeg atempo reference
  (decode + probe) -> JS stretch -> duration comparison -> windowed
  cross-correlation drift measurement -> WAV files for listening ->
  `out/results.json`.

## A real bug found and fixed along the way

The first run showed the JS output **systematically shorter** than the
ideal duration by 80-380ms (e.g. chunk-00009 at 1.25x: -378ms on a 9.6s
target -- a 4% error, clearly not "pitch-preserving time-stretch is
imprecise," something was actually being dropped).

Root cause: `soundtouchjs`'s `FilterSupport.fillOutputBuffer` only invokes
`pipe.process()` once its internal input FIFO holds a full `8192*2`-frame
block (`if (this.inputBuffer.frameCount < 8192 * 2) break;`). Fed a whole
buffer and drained with a plain `while (extract() > 0)` loop -- the
natural way to use it for "stretch this whole file" rather than
continuous real-time streaming -- **the last partial block (up to ~340ms
at 48kHz) never crosses that threshold and is silently dropped**, never
processed, never emitted. This is a well-known gotcha with driving
FIFO/streaming DSP libraries in "batch" mode, not a flaw in WSOLA itself.

Fix (in `lib/soundtouch-stretch.mjs`): pad the input with one full extra
block of trailing silence so the real tail is forced through `process()`,
then trim the output back to the tempo-ideal sample count (the padding
only ever contributes near-silence at the very end). After the fix,
duration error dropped to single-digit milliseconds across the board (see
table). **No alternative library was needed** -- this was a usage bug, not
an algorithm problem, so the brief's "try one alternative if the first is
bad" wasn't triggered.

## Measurement table

All 16 chunk x rate combinations. `jsErrMs` = JS output duration minus
`src_duration / rate` (the ideal). `ffErrMs` = same for the ffmpeg atempo
reference (included to show ffmpeg itself isn't perfectly exact either --
it's the baseline we're compared against, not a platonic ideal).
`drift[pos]` = best-alignment lag (ms) between the JS and ffmpeg outputs
at 10%/50%/90% of the chunk, via windowed (100ms) normalized
cross-correlation, +/-300ms search; `corr` is the correlation at that best
lag -- low correlation (<0.6) means the window landed on quiet/repetitive
audio where the "best lag" is not a trustworthy timing signal, not that
drift is actually large.

| chunk | rate | jsErrMs | start ms (corr) | mid ms (corr) | end ms (corr) |
|---|---|---|---|---|---|
| chunk-00003 | 1.25 | -5.2 | 4.1 (0.61) | 3.6 (0.95) | -6.4 (0.91) |
| chunk-00003 | 1.5  | -4.3 | -23.0 (0.34) | -0.9 (0.92) | -4.0 (0.86) |
| chunk-00003 | 1.75 | -3.7 | -1.2 (0.39) | 17.9 (0.78) | 18.8 (0.80) |
| chunk-00003 | 2.0  | -3.2 | 8.4 (0.47) | 16.4 (0.83) | 16.9 (0.59) |
| chunk-00008 | 1.25 | -5.2 | 4.6 (0.82) | 6.9 (0.75) | -5.6 (0.84) |
| chunk-00008 | 1.5  | -4.3 | -11.4 (0.74) | 6.0 (0.83) | -14.8 (0.77) |
| chunk-00008 | 1.75 | -3.7 | 9.4 (0.73) | 7.4 (0.84) | -1.8 (0.75) |
| chunk-00008 | 2.0  | -3.2 | -8.9 (0.59) | 18.1 (0.64) | 10.7 (0.73) |
| chunk-00009 | 1.25 | -5.2 | -9.1 (0.79) | 5.9 (0.83) | 3.2 (0.95) |
| chunk-00009 | 1.5  | -4.3 | 12.1 (0.53) | 18.0 (0.80) | 19.0 (0.77) |
| chunk-00009 | 1.75 | -3.7 | 6.9 (0.57) | -5.7 (0.75) | **227.0 (0.42)** [see below] |
| chunk-00009 | 2.0  | -3.3 | 3.9 (0.78) | 5.0 (0.73) | 20.7 (0.86) |
| chunk-00013 | 1.25 | -5.2 | 4.5 (0.87) | -2.4 (0.63) | -11.9 (0.74) |
| chunk-00013 | 1.5  | -4.3 | 4.3 (0.90) | 0.6 (0.67) | 25.4 (0.62) |
| chunk-00013 | 1.75 | -3.7 | 13.8 (0.78) | 31.1 (0.31) | 24.1 (0.59) |
| chunk-00013 | 2.0  | -3.2 | 15.3 (0.75) | 21.8 (0.29) | 35.0 (0.56) |

**Worst drift at correlation >= 0.6 (i.e. a trustworthy lock):
25.4ms** (chunk-00013, 1.5x, end). That is the number the GREEN verdict
rests on: **~25ms is 6-13% of a 200-400ms word** -- inaudible as
highlighting error, nowhere close to landing on the wrong word.

**The one outlier**: chunk-00009 at 1.75x reports 227ms of "drift" at the
end position, but at correlation 0.42 -- a weak lock, almost certainly the
search window (+/-300ms) latching onto a repeated phoneme/syllable rather
than tracking genuine drift. This is contradicted by the chunk's own
total duration match: `jsErrMs` for that exact run is -3.7ms, i.e. the JS
output's *total* length matches the ideal essentially exactly. Real
227ms of accumulated drift by 90% through the chunk is not compatible
with a 3.7ms total-duration error -- it would have to unwind by exactly
that amount in the last 10%, which is possible but a much simpler
explanation (bad correlation lock on repetitive content) fits both facts
without contradiction. Flagging it rather than hiding it: even taking
this number completely at face value, it is still just over half of one
word's duration, in one probe out of 48, on a chunk whose own duration
check says the algorithm was actually on time -- it would not change the
verdict, but it would change the drift claim from "25ms max" to "227ms
max, once, unexplained," so the honest read matters here.

Pattern across all 48 probes: drift does **not grow monotonically**
toward the end of a chunk (e.g. chunk-00008 1.5x: -11.4 -> 6.0 -> -14.8ms;
chunk-00013 1.25x: 4.5 -> -2.4 -> -11.9ms) -- it oscillates in a small
band, consistent with WSOLA's per-frame overlap-add search snapping to
slightly different block boundaries each analysis window, not with
systematic accumulation. That's exactly the "harmless" pattern the brief
asked to distinguish from "fatal."

## Objective audio sanity checks

Ran peak/RMS/clip/NaN checks on every JS-stretched output (`out/*_js.wav`):
no clipping, no NaN/Inf, RMS consistent across rates and comparable to the
source. This rules out gross corruption but is **not** a substitute for
listening -- an agent can't judge "does this sound warbly." Samples for
A/B are in `out/`, e.g.:

- `out/chunk-00013_1.5x_ffmpeg.wav` vs `out/chunk-00013_1.5x_js.wav`
- `out/chunk-00013_2x_ffmpeg.wav` vs `out/chunk-00013_2x_js.wav`
- all 4 chunks x all 4 rates x {ffmpeg, js} are present in `out/`.

**Honest quality expectation** (not independently verified by listening,
since this ran headless): SoundTouch/WSOLA is well-regarded for speech up
to ~1.5-1.75x with modest, generally-unnoticed artifacts; at 2.0x WSOLA
implementations typically start to show mild "warble"/graininess on
sustained vowels, more than `atempo` does at the same rate (atempo is also
WSOLA-family but ffmpeg's implementation is more mature/tuned). **The
person acting on this spike should listen to the 2.0x pair before treating
2.0x specifically as settled** -- the timing numbers say 2.0x is exactly
as safe for highlighting as the other rates (no separate breakdown at 2x
in the table above), but timing accuracy and perceived audio quality are
different axes and only the first was measured here.

## Algorithm/implementation choice

**soundtouchjs** (`npm soundtouchjs@0.3.0`, LGPL-2.1, JS port of the
SoundTouch library's WSOLA tempo-change algorithm). Chosen because:

- It's the exact thing the brief named as an acceptable off-the-shelf
  choice ("a vendored WSOLA/SoundTouch JS port is fine").
- It's designed for the Web Audio API's real-time processing model
  (`WebAudioBufferSource`, `getWebAudioNode` helpers for
  `ScriptProcessorNode`) -- i.e. it's a plausible base for the real
  `AudioWorklet` implementation in M8, not just a benchmarking tool.
- No native/WASM toolchain, no build step -- a single `dist/soundtouch.js`
  ES module, trivial to vendor into the app later.
- After the flush-padding fix above, it was accurate enough on the first
  try; no second library was needed.

## What M8 would need to change in `apps/web/src/player/AudioEngine.ts`

(Read only -- not modified, per the brief.) `AudioEngine.ts`'s scheduling
model chains buffers by their **actual, played duration**:

```
this.nextStart = startAt + (entry.buffer.duration - innerOffsetS);   // line 297
this.timeline.set(entry.chunkId, { ctxStart: startAt - innerOffsetS, duration: entry.buffer.duration });
```

If speed-changing happens by **pre-stretching each chunk's `AudioBuffer`
before `schedule()` is called** (the same "whole-buffer, offline" approach
this spike used, run in the Prefetcher's decode step rather than in
`AudioEngine` itself), then `entry.buffer.duration` *is already* the
post-stretch duration, and `AudioBufferSourceNode` still plays at its
default `playbackRate = 1`. Under that design, **the `nextStart`/`ctxStart`
chaining arithmetic in `AudioEngine.ts` needs no change at all** -- it
already treats `buffer.duration` as "whatever the buffer actually plays
for," which happens to be true whether or not the buffer was time-stretched
upstream. This is the strongest practical argument for GREEN: the riskiest
file in the playback path turns out not to need surgery, only a new
producer of `AudioBuffer`s feeding into the same `schedule()` entry point.

What *would* need new logic, not touched by this spike:

1. **Word-timing lookup must still be rate-scaled.** `AudioEngine.ts`
   itself doesn't touch word timings (that lives in a Highlighter using
   `getPosition()`'s `{chunkId, offsetS}`), but whatever maps `offsetS` to
   a word (`s`/`e` in the 1.0x sidecar) needs the same `t / rate` scaling
   `derive_speed_variant` (`audio_store.py:407-409`) does server-side today
   -- either scale the sidecar once when a rate is chosen (mirrors today's
   derived-sidecar shape exactly, easiest to reason about) or scale at
   lookup time. Either is fine; doing neither desyncs highlighting exactly
   the way this spike's drift measurement would predict.
2. **Mid-playback rate changes.** Nothing in `AudioEngine.ts`'s public
   surface (`schedule`, `pause`, `seekToChunk`) currently models "keep
   playing this chunk but re-stretch it and everything scheduled after
   it." A speed change while chunks are already scheduled would need to
   behave like a seek-in-place: capture current position (as `pause()`
   already does into `pendingStart`), re-stretch the buffer(s) at the new
   rate, recompute the equivalent `innerOffsetS` in the new buffer's
   timeline (`newInnerOffset = oldInnerOffset * (oldRate / newRate)`,
   mirroring the `1/ratio` scaling used everywhere else), and redeliver
   through the existing `schedule()` path. This is new logic in
   whatever orchestrates `AudioEngine` (`PlayerContext`/`Prefetcher`), not
   a change to `AudioEngine.ts`'s scheduling math itself, but it's real
   work and the one place `generation` tracking (already built for seeks,
   see the file's docstring) would need to be reused correctly.
3. **Stretch cost sits in the decode path, not playback.** JS stretch time
   measured here (Node, this laptop, CPU-only): 11-52ms per chunk (3.6s-
   17.9s of audio) -- a small fraction of chunk duration, cheap enough to
   run synchronously right after decode in the Prefetcher without a
   noticeable stall, though a real phone should be re-measured (this ran
   on a desktop CPU, not mobile).
4. **Downstream of AudioEngine, not in it**: per the plan, a GREEN verdict
   means the cache key drops its `s` (speed) dimension and M7.4 downloads
   1.0x only -- that's an M7.4/download-layer change, not an
   `AudioEngine.ts` one.

## Bottom line

- **GREEN.** Reliable (correlation >= 0.6) alignment drift maxes out at
  ~25ms across 4 chunks x 4 rates x 3 probe points -- well under one
  word's duration, oscillating rather than accumulating.
- **Duration is time-linear** once a real soundtouchjs usage bug (silent
  tail-drop under batch/offline driving) is worked around: JS output
  duration matches `src/rate` to within ~5ms, on par with ffmpeg atempo's
  own few-ms-to-1cs imprecision.
- **The scheduling code that would carry this (`AudioEngine.ts`) needs no
  changes** if speed is applied by pre-stretching whole buffers before
  `schedule()` -- the actual new work is in word-timing scaling and
  mid-playback rate-change handling, both outside this file.
- **Open item for the person deciding, not settled by this spike:**
  subjective audio quality at 2.0x, by ear, on `out/chunk-00013_2x_js.wav`
  vs `out/chunk-00013_2x_ffmpeg.wav`. Nothing objective here (peaks, RMS,
  clipping, duration, drift) is a proxy for "does 2.0x sound noticeably
  worse than the ffmpeg version," and that call should be made by
  listening, not inferred from these numbers.
