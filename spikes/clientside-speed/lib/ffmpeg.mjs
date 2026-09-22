// Thin wrappers around the ffmpeg/ffprobe CLI (matches
// apps/api/app/services/audio_store.py's `_run_ffmpeg`/`apply_atempo_opus`
// invocation shape, but shells out to the system binary instead of asyncio
// subprocess -- this is a throwaway spike, not app code).
import { execFileSync } from "node:child_process";
import { readFileSync, writeFileSync } from "node:fs";

const FFMPEG = "ffmpeg";
const FFPROBE = "ffprobe";

/** `_atempo_factors` from audio_store.py, ported verbatim: atempo only
 * accepts [0.5, 2.0] per instance so a ratio outside that range chains
 * instances. All four spike rates (1.25/1.5/1.75/2.0) are within range so
 * this always returns a single-element list here, but keep the real logic
 * so the filter string construction matches production exactly. */
export function atempoFactors(ratio) {
  if (ratio >= 0.5 && ratio <= 2.0) return [ratio];
  if (ratio > 2.0) return [2.0, ...atempoFactors(ratio / 2.0)];
  return [0.5, ...atempoFactors(ratio / 0.5)];
}

/** Reproduces `apply_atempo_opus`: same filter chain, same encode
 * settings (48k opus, mono, 24kHz encoder input). Writes the resulting
 * .opus to `outOpusPath`. */
export function ffmpegAtempoOpus(inOpusPath, ratio, outOpusPath, bitrate = "48k") {
  const filt = atempoFactors(ratio)
    .map((f) => `atempo=${f}`)
    .join(",");
  execFileSync(FFMPEG, [
    "-y", "-loglevel", "error",
    "-i", inOpusPath,
    "-af", filt,
    "-c:a", "libopus",
    "-b:a", bitrate,
    "-ac", "1",
    "-ar", "24000",
    "-f", "ogg",
    outOpusPath,
  ]);
}

/** Decodes any ffmpeg-readable audio file to raw interleaved 32-bit float
 * PCM at `sampleRate` (native decode rate if omitted), mono. Returns a
 * Float32Array. Opus always decodes at 48000Hz regardless of the encoder's
 * `-ar` setting (RFC 6716 mandates a 48kHz reference decode rate) -- we
 * decode "native" everywhere and keep sample rates consistent across a
 * given comparison rather than fighting that. */
export function decodeToFloat32(inPath, sampleRate) {
  const args = ["-y", "-loglevel", "error", "-i", inPath, "-f", "f32le", "-ac", "1"];
  if (sampleRate) args.push("-ar", String(sampleRate));
  args.push("pipe:1");
  const buf = execFileSync(FFMPEG, args, { maxBuffer: 1024 * 1024 * 512 });
  return new Float32Array(buf.buffer, buf.byteOffset, buf.byteLength / 4);
}

export function probeDurationS(path) {
  const out = execFileSync(FFPROBE, [
    "-v", "error",
    "-show_entries", "format=duration",
    "-of", "default=noprint_wrappers=1:nokey=1",
    path,
  ]);
  return parseFloat(out.toString().trim());
}

export function probeSampleRate(path) {
  const out = execFileSync(FFPROBE, [
    "-v", "error",
    "-select_streams", "a:0",
    "-show_entries", "stream=sample_rate",
    "-of", "default=noprint_wrappers=1:nokey=1",
    path,
  ]);
  return parseInt(out.toString().trim(), 10);
}

/** Writes a mono 16-bit PCM WAV from a Float32 [-1,1] buffer, for
 * A/B listening. */
export function writeWav16(path, float32, sampleRate) {
  const n = float32.length;
  const buf = Buffer.alloc(44 + n * 2);
  buf.write("RIFF", 0, "ascii");
  buf.writeUInt32LE(36 + n * 2, 4);
  buf.write("WAVE", 8, "ascii");
  buf.write("fmt ", 12, "ascii");
  buf.writeUInt32LE(16, 16);
  buf.writeUInt16LE(1, 20); // PCM
  buf.writeUInt16LE(1, 22); // mono
  buf.writeUInt32LE(sampleRate, 24);
  buf.writeUInt32LE(sampleRate * 2, 28); // byte rate
  buf.writeUInt16LE(2, 32); // block align
  buf.writeUInt16LE(16, 34); // bits per sample
  buf.write("data", 36, "ascii");
  buf.writeUInt32LE(n * 2, 40);
  for (let i = 0; i < n; i++) {
    let s = Math.max(-1, Math.min(1, float32[i]));
    buf.writeInt16LE(Math.round(s * 32767), 44 + i * 2);
  }
  writeFileSync(path, buf);
}

export function readFile(path) {
  return readFileSync(path);
}
