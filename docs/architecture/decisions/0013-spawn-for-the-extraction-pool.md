# 13. The extraction pool uses `spawn`, after `fork` and `forkserver` both failed

Date: 2026-09-19

## Status

Accepted

## Context

Extraction is CPU-heavy and must not block the event loop, so it runs in a
`ProcessPoolExecutor`. The API process is long-lived and multi-threaded
(asyncio's executor, the progress drain thread, aiosqlite's connection
thread). Forking a multi-threaded process risks the child deadlocking if
another thread held a lock — malloc arena, logging — at the moment of
`fork()`. The full pytest suite hung reproducibly.

## Decision

Both the pool and the `Manager` are created with an explicit
`multiprocessing.get_context("spawn")`. `forkserver` was tried first and
still hung under the test suite's rapid pool create/destroy churn, because
its helper is a long-lived singleton reused for every worker the process
ever spawns; `spawn` has no such reused fork source.

## Consequences

- Worker startup is slower and everything crossing the boundary must be
  picklable — accepted.
- Progress from inside the worker needs an explicit bridge: a
  `Manager().Queue()` the worker's sync callback writes to, a daemon
  thread blocking on `get()`, and `call_soon_threadsafe` back onto the
  loop, terminated by a `None` sentinel.
- Shutdown has to give in-flight tasks a bounded chance to finish, because
  cancelling a coroutine awaiting an already-running executor future does
  not stop the worker process — without that wait, the pool's `wait=False`
  shutdown abandons live workers.
- The negative results are recorded in the module docstring so the two
  faster-looking options are not retried.

## Source

`apps/api/app/services/extraction.py`, `apps/api/app/main.py`
