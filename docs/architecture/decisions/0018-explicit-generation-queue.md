# 18. Background generation order is explicit, not touch recency

Date: 2026-09-24

## Status

Accepted

## Context

Whole-book background synthesis started as a bare boolean per document.
With several books opted in, the scheduler picked between them by
most-recently-touched order — implicit, invisible to the user, and racy.
There was no way to say "this book first".

## Decision

`documents.queue_position` gives queued books an explicit, user-controlled
order. `services/generation.py` is the **only** code that writes either
that column or `background_synthesis`, and it maintains the invariant
`background_synthesis = 1 <=> queue_position IS NOT NULL`. The boolean
stays the single "is this queued?" flag, so the long-standing per-document
toggle and the Generate-all batch endpoint keep working unchanged; the new
column only says *in what order*.

## Consequences

- The generation panel can show, and let the user reorder, a real queue.
- A cross-cutting invariant is maintained by convention — one module owns
  two columns — which only holds as long as that ownership rule is
  respected; it is stated in `schema.sql`, in the module, and here.
- Queue state reported to the UI is *observed*, not inferred: the panel
  reads what the scheduler is actually synthesizing right now, rather than
  guessing from queue position, which is the bug this replaced.

## Source

`apps/api/app/services/generation.py`, `apps/api/app/services/scheduler.py`,
`apps/api/app/schema.sql`
