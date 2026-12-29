# 56. The reader first, then the voice on the CPU, then on the graphics card

Date: 2026-12-29

## Status

Accepted. Builds on ADR 28, 36, 38, 41 and 54; changes when the first engine of
ADR 28 starts.

## Summary

The window opens as soon as the api answers. The voice starts after it, first
on the CPU, and moves to the graphics card when something is read aloud.

## Context

Kotoba is also just a reader, but its splash screen waited for more than
reading needs:

- **The text of every book was checked before the api answered**, so that an
  update's better rules reach old books. Version 1.1.0 did that at every start,
  `dev` only after an update, but then it still held up the window: 28 of the
  31 seconds with 82 books.
- **The Kokoro engine started together with the api**, and Kotoba called it a
  failed start when that engine stopped.

The voice itself was slow to start with a graphics card: about 3 seconds on
the CPU against 7 to 9 on ROCm (PyTorch, and the kernels of a first pass), and
nothing could be read before that.

## Decision

1. **The window waits for the api only**, and the api only does what takes no
   time before it answers. The check of the books' text runs while the app is
   in use: in a worker process, the queued and last read books first, and never
   over a change made meanwhile. The other one-time checks (bad scans, where a
   book starts, its language) moved to a worker process too: in a thread they
   share Python's lock with SQLite, which gives it up for every row, and a query
   of 0.1 s took 6. `inflect` (0.9 s to import) loads at the
   first number.
2. **`engines.js` starts Kokoro's first process too**, once the window is open,
   as it does the voice models, and starts it again when it dies: at once, and after 30 s if that
   happens twice in a minute. Until it
   first answered, for a minute at most, it reads "loading" with the voices it
   had last time, and whoever asks for it waits. On Windows it still starts
   before the api, which has to know its port (ADR 37).
3. **Then it is loaded, on the CPU only** (`POST /api/engines/kokoro/load?cpu_only=true`),
   so the first Play is quick. Not with less than 3 GB of memory free. The
   window says nothing about it (`ahead`) until someone asks for the voice.
4. **The graphics card comes last.** Kokoro's first process gets
   `KOTOBA_CPU_FIRST=1`: it speaks with ONNX Runtime (ADR 41) and says
   `cpu_first` in `/health`. After the first part it made, the api looks
   whether the card has room and asks `POST /gpu`. The engine then loads the
   PyTorch model next to the other one and switches between two parts. If that
   fails, or there is no room, it stays on the CPU; if its process dies of it, for
   half an hour, or a broken driver would take the voice down again and again.
5. **With a full card, what is listened to is read on the CPU.** Preparing
   books still waits, so that it doesn't slow down a game.

## Consequences

- The window opens in 1 to 2 seconds, also after an update (measured with 82
  books: 31 s before, 1.9 s after).
- Who only reads uses no video memory. The voice holds about 600 MB of RAM
  until it was idle for 15 minutes.
- The first parts of a session are made by the other runtime: the same
  weights and timings, not bit for bit the same audio.
- With a graphics card this needs the ONNX model (330 MB) next to the PyTorch
  one. Without it the engine loads on the card as before, and fetches it for
  the next time.
- After an update a part can be read once with its old pronunciation, when
  Play comes before its book was checked. It is made again after that.

## Source

`apps/desktop/src/engines.js`, `apps/desktop/src/procs.js`,
`apps/api/app/services/startup_repairs.py`, `apps/api/app/services/engines.py`,
`engines/common/server.py`, `engines/kokoro/engine.py`
