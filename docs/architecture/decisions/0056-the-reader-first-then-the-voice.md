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
   over a change made meanwhile. What is made of a whole book waits for that
   book, which then goes first: an export, parts in another voice, and leaving
   the queue as prepared (`text_checks.py`). When that check fails twice, nothing
   waits for it any longer; the book then leaves the queue without being called
   prepared, and no audio of it is deleted. The other one-time checks (bad scans, where a
   book starts, its language) moved to a worker process too: in a
   thread they share Python's lock with SQLite, which gives it up for every row,
   and a query of 0.1 s took 6. All of them share one process, apart from those
   that read in books: when one dies, all it and its siblings were doing fails.
   `inflect` (0.9 s to import) loads at the first number.
2. **`engines.js` starts Kokoro's first process too**, once the window is open,
   as it does the voice models, and starts it again when it dies: at once, and after 30 s if that
   happens twice in a minute. An export waits for that up to 3 minutes and makes the
   part again, but gives up when the voice stops three times at one part, or five
   times in ten minutes. Until it
   first answered, for a minute at most, it reads "loading" with the voices it
   had last time, and whoever asks for it waits. On Windows it still starts
   before the api, which has to know its port (ADR 37), and nothing starts it
   again: when it dies before the window is open, that is a failed start.
3. **Then it is loaded, on the CPU only** (`POST /api/engines/kokoro/load?cpu_only=true`),
   so the first Play is quick. Not with less than 3 GB of memory free, nor
   when its model still has to be downloaded. The
   window says nothing about it (`ahead`) until someone asks for the voice.
   If it can't start on the CPU, that is the end of it: only a voice someone
   asked for is then loaded on the graphics card, when there is room. Without
   room the CPU gets another try a minute later: it may have been short of memory.
4. **The graphics card comes last.** Kokoro's first process gets
   `KOTOBA_CPU_FIRST=1`: it speaks with ONNX Runtime (ADR 41) and says
   `cpu_first` in `/health`. After the first part it made, the api looks
   whether the card has room and asks `POST /gpu`. The engine then loads the
   PyTorch model next to the other one and switches between two parts. If that
   fails, or there is no room, it stays on the CPU and is asked again later: 10
   minutes after a failure that may pass (out of memory; anything else three
   times at most), not at all without a card PyTorch can use. If its process dies
   of it, or later while it is on the card, it stays on the CPU for half an hour,
   or a broken driver would take the voice down again and again; no extra engines
   (ADR 36) start on the card then either. During the move
   the memory it will need counts as taken, and no voice is unloaded for it that
   was used in the last minute.
5. **With a full card, what is listened to is read on the CPU.** Preparing
   and exporting books still wait, so that they don't slow down a game. An
   export also waits when the card has room again, but not enough for its voice;
   with a voice that needs more than Kotoba may ever use there, it fails and
   says so.
6. **A card without room for the voice counts as full** (`EngineManager.books_wait`),
   also when it isn't over its limit. Only what other apps use counts, not
   what Kotoba's own voices hold, loaded or not (PyTorch keeps some memory after
   an unload); before books begin to wait, those are asked what they hold now. While a voice model loads, what it still needs may be its own
   already: books don't begin to wait then, but the voice doesn't move to the
   card either until that is done. That is looked at every 3 seconds, from
   before the first part is made: after a cold start a book in the queue is
   either not begun, or begins on the CPU and moves on after a part. It goes on
   by itself, with 256 MB more than needed, so that it doesn't stop and start
   around the limit. How long that takes is up to the other apps: when they
   always use that much, only a smaller "Video memory to keep free" helps, which
   the banner says. Books don't wait, and are made on the CPU, when the voice
   has its place there: no card, one that can't be read or that PyTorch can't
   use, Kotoba set to the CPU, a voice that needs more than Kotoba may ever use
   on the card, and for about the 10 or 30 minutes after a move that failed or
   died. One rule decides that (`_belongs_on_cpu`), also with a card over its
   limit, and also after the voice was unloaded or its process started again: no
   part would be made that could tell. A voice that starts on the card doesn't
   wait here with a card that is nearly full: loading it is refused, as before.
   Before its first load it says "cpu", like one that will really run there:
   `/health`'s `gpu_usable` tells them apart, once an engine here has loaded
   PyTorch. Until then such a voice doesn't wait, and loading it tells: a wait
   for a card it can't use might never end.
   With a card over its limit it waits, and the banner says what helps. One that
   needs more than Kotoba may ever use there doesn't: its parts fail, and say how
   much it needs, until Kotoba may use enough: then they are made after all. What it was seen to hold isn't enough for that, when the number
   in `engines.yaml` does fit: it is loaded again, which corrects it. What Kotoba's own voice takes on top of its need at rest,
   while it speaks, doesn't put the card over its limit, though it can use some
   of the memory to keep free then. That goes for one voice at a time, or several
   would go far over it together. Books go on once there is room to spare again;
   who listens to a voice that is still on the card as soon as the card is under
   its limit. `tests/test_books_wait.py` has every case.

## Consequences

- The window opens in 1 to 2 seconds, also after an update (measured with 82
  books: 31 s before, 1.9 s after).
- Who only reads uses no video memory. The voice holds about 600 MB of RAM
  until it was idle for 15 minutes; on the graphics card still for one minute.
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
