# 1. Engines are HTTP containers behind one shared contract

Date: 2026-09-12

## Status

Accepted

## Context

The app has to support several TTS models with mutually hostile dependency
trees (different torch versions, different tokenizers, ROCm wheels pinned
per model), only one of which can realistically hold the GPU at a time. The
obvious alternative was importing each model as a Python library inside the
API process.

## Decision

Every engine is its own container speaking one HTTP contract — `/health`
`/info` `/voices` `/load` `/unload` `/synthesize` — implemented **once** in
`engines/common/server.py`. A concrete engine supplies only an
`EngineBackend` (`engines/common/backend.py`): `load`, `prepare`, `synth`,
`voices`. That backend file is the only place that imports torch or a model
library.

## Consequences

- Dependency isolation is total; Chatterbox's requirements cannot break
  Kokoro's, and the API image needs no torch at all.
- `/load` and `/unload` become remotely controllable, which is what makes
  VRAM arbitration possible at all (see ADR 9).
- One contract test (`tests/contract/`) runs unmodified against any engine
  container, so adding an engine is mostly proving it passes.
- The cost is a network hop and a serialization boundary per chunk — paid
  deliberately, and invisible next to synthesis time.
- A second cost is schema duplication; see ADR 2.

## Source

`engines/common/server.py`, `engines/common/backend.py`, `engines/*/engine.py`,
`apps/api/app/engines.yaml`
