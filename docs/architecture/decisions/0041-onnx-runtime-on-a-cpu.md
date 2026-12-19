# 41. Kokoro runs on ONNX Runtime on a CPU, on PyTorch on a GPU

Date: 2026-12-19

## Status

Accepted. Part 2 of #108. Part 3 takes PyTorch out of the CPU install.

## Context

On a computer without a supported GPU, Kotoba loaded PyTorch only to run
Kokoro. Since #139 the engine can also run the same weights on ONNX Runtime
(`KOKORO_RUNTIME=onnx`), with neither PyTorch nor the `kokoro` package.

Measured on a Ryzen 7 7700 (8 cores) that was also doing other work:

| | PyTorch | ONNX Runtime |
|---|---|---|
| Engine memory after a whole chapter (13.5 min of audio) | 1.9 GB | 0.7 GB |
| Highest | 2.2 GB | 1.05 GB |
| Seconds of work per second of audio, back to back | 0.17 to 0.18 | 0.13 to 0.16 |
| Word timings of that chapter (2404 words) | | identical |

## Decision

- `ENGINE_DEVICE=cpu` uses ONNX Runtime, anything else PyTorch. The desktop
  app already sets `ENGINE_DEVICE` from the runtime flavor, so nothing else
  has to know. `KOKORO_RUNTIME=torch|onnx` overrides it.
- The `fp32` export is used. The 8-bit ones differ audibly more and aren't
  faster on a CPU.
- The ONNX model (325 MB) is downloaded at the first use after the update,
  with progress. If that fails and the PyTorch model is still there, the
  engine uses PyTorch until the next start: an update made offline must not
  take the voice away.
- **The output is scaled by 1/1.44.** The export is 3.2 dB louder than the
  PyTorch model, the same in all voices, which clipped loud speech and would
  be heard in a book with audio from both. After that the two differ little
  more than two PyTorch runs with another seed do.
- **ONNX Runtime gives its memory back after every run** (arena shrinkage).
  Otherwise it keeps the biggest run so far, and the engine grew to 1.35 GB
  in a chapter. No measurable cost in speed.
- The engine reports its device as `cpu`, as it did with PyTorch. The api
  goes by that name to keep it out of the video memory budget and to file its
  speed under "cpu".
- Audio made earlier stays: its key is the engine, voice and speed, not the
  runtime. A book can so contain audio from both.

## Consequences

- A seed no longer gives the same audio twice on a CPU: ONNX Runtime's noise
  takes none. The retries of the hallucination guard (ADR 6) still get a new
  attempt each time.
- Until part 3 the install is no smaller, and people who update keep the
  PyTorch model on disk next to the new one (330 MB). Part 3 can remove it
  together with PyTorch.
- With `ENGINE_DEVICE=cuda` and no usable GPU the engine still falls back to
  PyTorch on the CPU: that runtime has PyTorch anyway.
- Windows gets this too, as it is CPU only, but it wasn't tested there.
