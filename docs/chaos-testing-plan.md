# Chaos testing plan

Goal: find bugs that only show up when something around Kotoba misbehaves --
an engine that hangs or dies, a process killed mid-write, a full disk, a
flaky phone connection, two requests racing -- instead of on the happy path
the normal suite covers.

Everything here runs on the laptop, CPU only, with small inputs (a sentence
or two of text per synthesis). Nothing here goes into `just test`: it lives
behind a separate `just chaos` recipe with a time budget and a seed, so a
failure can always be replayed (`CHAOS_SEED=1234 just chaos`).

## What "a bug" means here

Every chaos run checks the same invariants afterwards. A violation is a bug,
whatever caused it:

1. **No stuck work.** Every chunk/job ends `ready`, `degraded`, `failed` or
   `pending` (to be retried). Nothing stays `synthesizing` once the scheduler
   is idle, and the book's progress matches the files on disk.
2. **No corrupt files.** Every `.opus` decodes, every timings `.json` parses
   and matches its audio, and no `.tmp` files are left behind after a clean
   restart.
3. **DB and disk agree.** A `ready` chunk has its audio; audio with no row is
   either adopted or cleaned up, never served for the wrong text.
4. **The api stays up.** No 500s from bad input, no unhandled task
   exceptions in the log, SSE streams keep sending and end cleanly.
5. **Recovery is automatic.** After a restart, the library loads and
   generation carries on without the user doing anything.
6. **Errors are readable.** A failure shows up in the failed-parts list
   with a message (`job_runner.describe_exc`), not silently.

A shared `check_doc(db, doc_id, engine, voice)` helper (in
`apps/api/tests/chaos/invariants.py`) checks 1-3 so every level below uses
the same definition.

## Level 1: bad input (fuzzing)

Cheap, in-process, finds the most per hour.

**textpipe** (`packages/textpipe/tests/chaos/`)
- `hypothesis` strategies for text: mixed scripts, RTL, zero-width and
  combining characters, no punctuation, one 2 MB line, only whitespace,
  lone surrogates. Targets `normalize`, `sentences`, `chunk`, `clean`.
  Properties: no exception, terminates within a time limit, chunks
  concatenate back to the normalized text, every chunk is under the size
  cap, char offsets stay inside the text.
- Corrupt files: take `samples/*.pdf` and an EPUB and mutate them (truncate
  at random offsets, flip bytes, drop the xref table, zip with a missing
  OPF, an EPUB with a 1 GB declared entry, password-protected PDF). Run
  `pipeline.run` on each. Expected: a clean `TextpipeError`-style failure
  or a usable result, never a hang, crash of the worker, or unbounded
  memory.

**api** (`apps/api/tests/chaos/test_schema_fuzz.py`)
- `schemathesis` against the FastAPI OpenAPI schema, in-process via the
  ASGI app (no server). Checks: no 5xx, responses match the schema, no
  traceback text in bodies. Skip the endless SSE endpoints (see
  `CLAUDE.md`, "Testing SSE endpoints").
- Upload endpoint with the corrupt files above, plus a wrong extension,
  a 0-byte file, and a file that's renamed while extraction runs.

## Level 2: a misbehaving engine (in-process)

Wrap `apps/api/tests/fake_engine.py` in a `ChaosPolicy` (seeded RNG,
`apps/api/tests/chaos/policy.py`)
that, per request, picks one of:

| Fault | What the fake does |
|---|---|
| hang | sleeps past the client timeout on `/synthesize` |
| 503 | "still loading" for N calls, then recovers |
| 500 | engine error with a body |
| drop | raises `httpx.ConnectError` / `RemoteProtocolError` mid-request |
| bad audio | truncated or non-WAV base64, zero samples |
| bad timings | words out of order, offsets past the text, empty list |
| schema | missing fields / wrong types (validated by `engine_schemas.py`) |
| vanish | `set_unreachable(True)` for a while, then back |
| slow | correct answer after a random 0-3 s delay |

Then drive real code paths -- `Scheduler`, `JobRunner`, `EngineManager`,
`engine_scaler`, the engine pool -- through a short book (5-20 chunks) with
a fault rate of 10-50 %, and assert the invariants plus:

- transient faults (503, drop, vanish, hang) eventually succeed via the
  existing retry/backoff, with no duplicated chunk audio;
- permanent faults (bad audio, schema) mark that chunk `failed` with a
  message and don't block the rest of the book;
- the SSE progress stream (via `conftest.read_sse`) reaches 100 % or reports
  the failure, and progress never goes backwards;
- deleting the document while faults are being retried stops all work for
  it (the deleted-doc set in the scheduler).

Run each scenario over many seeds (e.g. 200 seeds x a few seconds each,
sharded with pytest-xdist).

## Level 3: kill and starve real processes

A small Python driver, `scripts/chaos/kill_loop.py`, that starts the api with
`uv run` (temp data dir, the CPU Kokoro engine or the fake engine served
over a socket), uploads a tiny document, starts generation, and then in a
loop picks a fault at a random moment:

- `SIGKILL` the api, the engine, or a textpipe worker in the
  `ProcessPoolExecutor`; restart what was killed.
- `SIGSTOP` the engine for 30 s (looks alive, answers nothing), then
  `SIGCONT`.
- Point the audio dir at a small tmpfs and fill it; then free it.
- Make the data dir read-only for a while.
- Hold an exclusive SQLite lock from another connection for 10 s.

After each round: graceful restart, then `check_doc`.

Things worth aiming at, from reading the code:

- `audio_store.write` writes `.opus.tmp` and `.json.tmp` and renames them one
  after the other. A kill between the two renames leaves new audio with old
  timings (or the reverse). Does `reconcile_stale_synthesizing` notice?
- `write()` uses a fixed `.tmp` name and relies on running serially per
  chunk. Anything that breaks that assumption (scale-up racing a retry, two
  engines on the same chunk) is a collision.
- Startup repair in `main.py`'s lifespan (`reclassify_stale_degraded_chunks`,
  `reconcile_stale_synthesizing`, the library sync) running against a half
  written state, and running twice (killed during startup).
- Exports (`services/export.py`) killed mid-mux: partial file left in the
  library, or a row that claims it's done.
- `shutdown.py`: the desktop sends SIGTERM on window close -- is anything
  still being written when the process exits?

## Level 4: phone <-> desktop link

The phone opens connections through the reverse dialer (ADR 32,
`apps/desktop/src/phone/`), downloads bundles/chunks and syncs progress,
bookmarks and Connect state. Put a fault-injecting relay between them:

- `scripts/chaos/flaky_relay.py`: a TCP relay with seeded latency, jitter,
  bandwidth caps, random connection resets, and "black hole" periods (stays
  open, forwards nothing).
- Run `just mobile-linux` pointed through the relay, and a scripted
  session: download two books, play, seek, bookmark, move playback with
  Connect, lose the link mid-download, come back after 1 min / 1 h / 25 h
  (fake clock).

Checks: downloads pause and resume without duplicate or corrupt files
(`chunk_download_test.dart` covers parts of this in-process; extend it with
the same fault table as level 2 via a fake `http.Client`), stale requests
are dropped per the 24 h rule, reading progress and bookmarks converge on
both sides (last write wins, nothing lost), and only one device plays at a
time after reconnect.

## Level 5: races

In-process with `httpx.AsyncClient` and `asyncio.gather`, many seeds:

- delete / trash / restore a document while it's generating or exporting;
- start generation twice for the same book, or change voice mid-run;
- library rescan while an upload is being extracted;
- phone progress update and desktop progress update for the same book at
  the same moment;
- engine scale-down while a job on that instance is finishing.

Assert invariants plus "the final state is one of the states you'd get by
running the requests one at a time".

## Tooling and layout

- New dev dependencies: `hypothesis`, `schemathesis` (api + textpipe dev
  groups). The relay and kill loop are stdlib-only scripts.
- `apps/api/tests/chaos/` and `packages/textpipe/tests/chaos/`, marked
  `@pytest.mark.chaos` and deselected by default (`-m "not chaos"` in
  `pytest.ini`/`pyproject.toml`), so `just test` stays under a minute.
- `just chaos [minutes] [level]` runs the levels in order with a time
  budget; `CHAOS_SEED` replays one run. Failing seeds and their logs go to
  `data/chaos/<timestamp>/`.
- Every bug found becomes an ordinary, deterministic regression test in the
  normal suite, then gets fixed in its own PR.
- Optional: a nightly `just remote chaos 60` on `arch-server` for long runs
  and the real ROCm engines (that's where the Zonos GPU hangs lived).

## Order of work

1. `check_doc` + level 2 `ChaosPolicy` on the fake engine (one PR):
   cheapest way into the scheduler, which is the most complex part.
2. Level 1 fuzzing for textpipe and the api schema.
3. Level 5 races (reuses level 2's setup).
4. Level 3 kill loop.
5. Level 4 phone relay.

Each step is worth running for a while before starting the next; stop
adding levels when they stop finding things.

## Findings so far

Level 2 (`just chaos`, `apps/api/tests/chaos/`) on its first runs. Each
is pinned down in `apps/api/tests/test_chaos_findings.py` as an
`xfail(strict=True)` test, to be fixed in its own PR:

1. **An engine that dies mid-request fails the part for good.** httpx
   raises `RemoteProtocolError`/`ReadError` there, which
   `job_runner._is_engine_unreachable_exc` doesn't count as engine-side
   (only `ConnectError`, timeouts, `EngineUnreachableError`), and
   `EngineManager`'s retry loop doesn't retry it either. Three engine
   crashes on one part (an OOM, a ROCm fault, the desktop restarting the
   engine) and the part is `failed` without the `[transient]` tag, so it
   is never healed when the engine comes back.
2. **Zero-sample audio is saved as a part.** A real engine returns 0
   samples when the output is all below `trim_silence`'s threshold
   (`engines/common/audio.py`). The api records it as `degraded` with a
   header-only Ogg file (ffprobe: "End of file") and never redoes it, so
   that sentence is missing from the book.
3. **Minor: engine word timings aren't sanity-checked.** A word with
   `e < s` (an aligner glitch) is stored as-is, which can confuse the
   read-along highlight. The engine's `_fit` clamps each time into
   `[0, duration]` but doesn't keep their order.
