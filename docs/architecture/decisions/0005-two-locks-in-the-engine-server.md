# 5. The engine server holds two locks, not one

Date: 2026-09-21

## Status

Accepted

## Context

A synthesis request has two phases with different resource needs: a CPU
phase (text to phonemes — G2P frontends are rarely reentrant) and a GPU
phase. With a single lock around the whole request, the GPU sat idle for
the entire duration of every request's phonemization, which is very visible
under a batch workload like "Generate all".

## Decision

`_prepare_lock` serializes the CPU phase and `_synth_lock` the GPU phase,
as two separate locks, so request B's phonemization runs while request A
holds the accelerator.

## Consequences

- The GPU stays busy across back-to-back requests, which is the whole point.
- Real concurrency inside one process is still capped at roughly two
  in-flight chunks — one preparing, one synthesizing. That ceiling is what
  later forced ADR 10.
- `EngineBackend` implementations must keep `prepare` and `synth` genuinely
  separable; the split is part of the backend contract, not an internal
  detail.

## Source

`engines/common/server.py`, `engines/common/backend.py`,
`engines/common/tests/test_two_phase_synth.py`
