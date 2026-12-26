# 43. The CPU runtime has no PyTorch; voice models bring their own packages

Date: 2026-12-19

## Status

Accepted. Part 3 of #108. Builds on ADR 41; changes ADR 38, where every
voice model's packages were installed on first run.

## Context

Since ADR 41 Kokoro runs on ONNX Runtime on a CPU, but the desktop app still
installed PyTorch there, and everything Kitten TTS and Zonos 3 need: 1.9 GB,
most of it for models that most people never download.

## Decision

- **The CPU lock file holds only what the api and Kokoro need** (89 packages).
  The rest (PyTorch, transformers, faster-whisper and what they pull in, 29
  packages) is in `requirements-cpu-models.txt`.
- **Both come from one resolution.** `scripts/lock-desktop-runtime.sh`
  resolves everything together, resolves the base at those versions, and
  writes down the difference (`scripts/split-lock.py`).
- **The second part is installed when a voice model is first needed** (since
  2026-12-23: when its engine is first wanted, ADR 38), as
  one set for all of them. Splitting it per model would save little: PyTorch
  is most of it, Kitten's text front end and Zonos both need it.
- **It goes into a folder of its own** (`runtime/models-cpu-<hash>`), which
  only the voice models' engines get on `PYTHONPATH`. The venv the api and
  Kokoro are running from is never changed, so reading goes on during the
  install, and a failed install can't break them.
- **The desktop app installs, the api shows.** The app reports to
  `PUT /api/engines/packages`; a model whose engine is wanted is then "downloading" with
  stage `installing`. Its download size in Settings includes the packages.
  A failed install is shown there and tried again after 30 seconds.
- **GPU runtimes stay as they were**: Kokoro needs PyTorch there.
- **Windows** gets only the base. It offers no other voice models yet.
- **The old PyTorch model (330 MB) is deleted** once the ONNX model is loaded
  and there is no PyTorch. Only in the desktop app, whose model cache is its
  own (`KOTOBA_OWN_MODELS`); elsewhere other programs may share the cache.

## Consequences

- Measured on Linux: the runtime takes 0.6 GB (505 MB of packages, 110 MB
  Python). Downloading a voice model adds 1.4 GB.
- An update changes the lock file, so the app sets itself up again at the next
  start, which needs internet, and then deletes the old runtime. A voice model
  gets its packages again the next time it is needed.
- ADR 41's fallback to the PyTorch model only helps where PyTorch is
  installed: not in the desktop app on a CPU any more. `KOKORO_RUNTIME=torch`
  doesn't work there either.
- The packages stay when no voice model is in use. Removing a
  model's download removes its weights only.
