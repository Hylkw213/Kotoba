# 11. Kokoro is a pool of six containers, not one

Date: 2026-09-25

## Status

Accepted. **Deployment removed 2026-09-29**: the desktop app and the repo
route both now run a single `engine-kokoro` container
(`engine-kokoro-2..6`, `engines.yaml`'s `replica_urls`, `KOKORO_REPLICAS`
and `ENGINE_URLS_KOKORO` are gone). The pool-aware code described below
(`scheduler.py`, `engines.py`) is untouched and still runs — it just
iterates over a pool of one now. See the CHANGELOG's 2026-09-29 entry.
The pool came back later as natively spawned engines sized by the engine
scaler. Its "one document per replica" claim rule is superseded by ADR 36:
every replica now works on the same queued book.

## Context

Background generation of whole books was slower than the GPU could go.
Firing more concurrent requests at the single Kokoro container did not
help: one process's own prepare/synth locks (ADR 5) cap real concurrency at
about two in-flight chunks regardless of request volume. The bottleneck was
a process-level lock, not the device.

## Decision

Kokoro runs as six independent containers, each its own process with its
own pair of locks. The scheduler dispatches per **instance**: replica 0 is
*reserved* for priority and position work (and is the only one with a host
port, so every pre-existing caller and tool still works), and every other
replica claims exactly one queued document at a time and drains only that
document. `_claimed_docs` is the sole cross-instance coordination.

## Consequences

- Several chunks are genuinely on the GPU at once, which is what the
  hardware could always do.
- Playback never queues behind background work: the reserved instance
  re-checks priority and position ahead of every dispatch slot.
- Degradation is bounded by design — a claim is released when its document
  is exhausted, deleted, starts playing, or its instance is backed off — so
  a shrinking pool slows the queue but can never stall it.
- Same-engine replicas are mutually coresident by construction,
  independent of the `coresident` flag, which only governs competition
  between *different* engines.
- The replicas are five near-identical Compose service blocks rather than
  `deploy.replicas: 5`, because a scaled service gets one load-balanced
  hostname and the manager needs to address each replica individually.

## Source

`apps/api/app/services/scheduler.py`, `apps/api/app/services/engines.py`,
`apps/api/app/engines.yaml`, `docker-compose.yml`
