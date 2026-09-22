// Runs the vendored soundtouchjs (WSOLA-based tempo change, pitch held
// constant) over a raw mono PCM buffer, entirely off the Web Audio API --
// `WebAudioBufferSource` only needs an object with `numberOfChannels` +
// `getChannelData()`, which we fake, so this runs fine under plain Node.
import { SimpleFilter, SoundTouch, WebAudioBufferSource } from "soundtouchjs";

/**
 * @param {Float32Array} mono input samples, [-1, 1], single channel
 * @param {number} tempo playback speed multiplier (1.5 = 1.5x faster, pitch preserved)
 * @returns {Float32Array} time-stretched mono output
 */
// soundtouchjs's `FilterSupport.fillOutputBuffer` only calls
// `pipe.process()` once its internal input FIFO holds a full 8192*2-frame
// block (`if (this.inputBuffer.frameCount < 8192 * 2) break;`, see
// node_modules/soundtouchjs/dist/soundtouch.js). Driven "batch" style --
// feed the whole buffer, drain until extract() returns 0 -- the LAST
// partial block (up to ~16384 frames, ~341ms at 48kHz) never crosses that
// threshold and is silently dropped, never processed, never emitted. This
// is a real bug in naive/offline use of the library (it's designed for a
// continuously-fed real-time stream, where there's always more data
// coming). The fix: pad the input with one full block of trailing silence
// so the real tail does get pushed through `process()`, then trim the
// output back to the tempo-ideal sample count (the padding only ever
// contributes near-silence at the very end, so trimming it away doesn't
// discard real content).
const FLUSH_PAD_FRAMES = 8192 * 2 * 4;

export function soundtouchStretch(mono, tempo) {
  const padded = new Float32Array(mono.length + FLUSH_PAD_FRAMES);
  padded.set(mono, 0);
  const fakeBuffer = {
    numberOfChannels: 1,
    length: padded.length,
    getChannelData: () => padded,
  };
  const source = new WebAudioBufferSource(fakeBuffer);
  const st = new SoundTouch();
  st.tempo = tempo;
  st.pitch = 1.0; // pitch-preserving: only tempo changes
  const filter = new SimpleFilter(source, st);

  const HOP = 4096;
  const tmp = new Float32Array(HOP * 2); // interleaved "stereo" (mono duplicated)
  const parts = [];
  let total = 0;
  let n;
  // eslint-disable-next-line no-cond-assign
  while ((n = filter.extract(tmp, HOP)) > 0) {
    const part = new Float32Array(n);
    for (let i = 0; i < n; i++) part[i] = tmp[i * 2];
    parts.push(part);
    total += n;
  }
  const out = new Float32Array(total);
  let off = 0;
  for (const p of parts) {
    out.set(p, off);
    off += p.length;
  }
  const idealFrames = Math.round(mono.length / tempo);
  return out.subarray(0, Math.min(idealFrames, out.length));
}
