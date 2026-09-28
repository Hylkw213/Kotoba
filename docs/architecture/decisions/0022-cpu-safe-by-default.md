# 22. The stack is CPU-safe by default; the GPU is an opt-in overlay

Date: 2026-09-16

## Status

Accepted

## Context

The project targets a ROCm GPU, but it is developed on a laptop without
one, tested in CI-like conditions, and should be runnable by someone whose
hardware differs. ROCm settings (`/dev/kfd`, `/dev/dri`, `group_add` with
host-specific GIDs, MIOpen tuning) are not portable and fail loudly on a
machine that lacks them.

## Decision

`docker-compose.yml` is CPU-safe and GPU-neutral. Every ROCm-specific
setting lives in `compose.gpu.yml`, and `scripts/detect-gpu.sh` checks for
`/dev/kfd` and includes the overlay automatically via `COMPOSE_FILE` — or
omits it, and builds a CPU torch wheel instead. Engines double-check
`torch.cuda.is_available()` themselves and fall back to CPU with a warning
rather than failing.

## Consequences

- The same commands work on both machines with no per-host editing, and
  the CPU path degrades in speed rather than breaking.
- The overlay hardcodes the dev host's `video`/`render` GIDs, which another
  host must edit — called out in the README's prerequisites.
- Timeouts tuned on a GPU (~45x realtime) are wrong on a CPU (~2.5x), so
  the browser E2E suite takes an `E2E_TIMEOUT_SCALE` multiplier instead of
  pretending one set of numbers fits both.

## Source

`docker-compose.yml`, `compose.gpu.yml`, `scripts/detect-gpu.sh`
