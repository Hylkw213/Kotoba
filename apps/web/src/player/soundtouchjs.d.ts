/**
 * `soundtouchjs` (0.3.0) ships no type declarations (plain ESM,
 * `node_modules/soundtouchjs/dist/soundtouch.js`, no `.d.ts`, no `types`
 * field in its `package.json`). This is a minimal ambient declaration
 * covering only what `timeStretch.ts` actually calls -- not a full port of
 * the library's surface.
 */
declare module "soundtouchjs" {
  /** The subset of `AudioBuffer` that `WebAudioBufferSource` reads from. */
  export interface SoundTouchAudioBufferLike {
    numberOfChannels: number;
    length: number;
    getChannelData(channel: number): Float32Array;
  }

  export class WebAudioBufferSource {
    constructor(buffer: SoundTouchAudioBufferLike);
  }

  /** The internal WSOLA tempo-change pipeline. `SoundTouch` constructs one
   * (`.stretch`) hardcoded to 44100Hz (`Stretch`'s constructor calls
   * `setParameters(44100, ...)` with no way to override it at
   * construction) -- `SoundTouch` itself exposes no `sampleRate` setter,
   * so `.stretch.setParameters(actualSampleRate, 0, 0, overlapMs)` (0 for
   * `sequenceMs`/`seekWindowMs` keeps the library's tempo-dependent auto
   * calculation) is the only way to correct it for non-44100Hz audio. Left
   * uncorrected, analysis window/overlap lengths (computed in *samples*
   * from an assumed sample rate) represent the wrong real-world duration
   * for audio at a different rate -- see `timeStretch.ts`. */
  export class SoundTouchStretchPipe {
    setParameters(sampleRate: number, sequenceMs: number, seekWindowMs: number, overlapMs: number): void;
  }

  export class SoundTouch {
    tempo: number;
    pitch: number;
    rate: number;
    stretch: SoundTouchStretchPipe;
  }

  export class SimpleFilter {
    constructor(source: WebAudioBufferSource, pipe: SoundTouch);
    /** Pulls up to `numFrames` interleaved (stereo) frames into `target`
     * (length >= `numFrames * 2`); returns the number of frames actually
     * extracted (0 when exhausted). */
    extract(target: Float32Array, numFrames?: number): number;
  }
}
