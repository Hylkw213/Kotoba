# Chaos testing findings (2026-12-14)

Results of the first full chaos run over all five levels of
[the chaos testing plan](chaos-testing-plan.md): bad input, a misbehaving
engine, killed and starved processes, a flaky phone link, and racing
requests. Everything ran on the laptop (CPU, fake engine), with small
books.

**Summary.** Kotoba recovers well from crashes and restarts. Across about
100 rounds of `kill -9`/`SIGTERM`/`SIGSTOP` on the api and the engine, no
book got stuck, no file was corrupt and the database stayed intact.
Racing requests, damaged files, the phone downloader and the desktop's
phone dialer held up too. The weak spot is **classifying failures**:
several kinds of trouble that aren't the part's fault (an engine that
crashes mid-answer, garbage from the engine, a full disk) fail parts for
good, and one dead extraction worker breaks every later import until
Kotoba restarts.

| # | Severity | Finding | Level |
|---|---|---|---|
| [F-1](#f-1-engine-side-failures-other-than-connect-errors-fail-parts-for-good) | High | An engine that dies mid-answer (or sends garbage) fails parts for good | 2 |
| [F-3](#f-3-one-dead-extraction-worker-breaks-every-later-import) | High | One dead extraction worker breaks every later import until restart | 3 |
| [F-4](#f-4-a-full-or-read-only-disk-fails-parts-for-good-within-seconds) | Medium | A full or read-only disk fails parts for good, within seconds | 3 |
| [F-2](#f-2-zero-sample-engine-audio-is-saved-as-a-part) | Medium | Zero-sample engine audio is saved as a part and never redone | 2 |
| [F-5](#f-5-a-damaged-epub-shows-a-raw-zlib-error) | Low | A damaged EPUB shows a raw zlib error | 1 |
| [F-6](#f-6-sigterm-during-an-extraction-logs-unhandled-task-errors) | Low | SIGTERM during an extraction logs unhandled-task tracebacks | 3 |
| [F-7](#f-7-the-openapi-schema-doesnt-describe-the-errors-the-api-returns) | Low | The OpenAPI schema doesn't describe the errors the api returns | 1 |
| [F-8](#f-8-split_long_text-recurses-once-per-piece) | Low (latent) | `split_long_text` recurses once per piece: quadratic, crashes on huge input | 1 |
| [F-9](#f-9-engine-word-timings-arent-sanity-checked) | Low | Engine word timings aren't sanity-checked | 2 |
| [F-10](#f-10-a-control-character-in-a-voice-id-gives-a-500) | Low | A control character in a voice id gives a 500 | 1 |
| [F-12](#f-12-the-sentence-splitter-cuts-words-in-two) | Medium | The sentence splitter cuts words in two ("tips taff"), in 1 of 8 real books | books |
| [F-14](#f-14-a-scanned-pdf-can-take-45-to-68-gb-to-import) | Medium | A scanned PDF can take 4.5 to 6.8 GB to import | books |
| [F-13](#f-13-gutenberg-back-links-are-read-aloud) | Low | Gutenberg "back" links on picture pages are read aloud | books |
| [F-11](#f-11-a-stopped-export-leaves-its-part-synthesizing) | Low | A cancelled or failed export leaves its part `synthesizing` | session |

F-11 to F-14 come from the second round, [real books and long
sessions](#real-books-and-long-sessions) (2026-12-15).

**Status (2026-12-15): all fixed.** F-1 to F-12 in PR #43, F-13, F-14 and
two leftovers of F-8 and F-11 on the `chaos-testing` branch. The sections
below describe each problem as it was found; "Fixed" lines say what
changed. The tests that pinned them are now ordinary regression tests
(`apps/api/tests/test_chaos_findings.py`,
`packages/textpipe/tests/test_chaos_findings.py`). Pin a new finding there
as `xfail(strict=True)` until its fix lands.

The 52 corpus books that had F-12, F-13 or F-14 were imported again with
the fixes: no word cut in two, no repeated "back", and no book over 2.3 GB
(the scanned PDFs 1.2 to 1.7 GB).

---

## F-1: engine-side failures other than connect errors fail parts for good

**Severity: high.** This is the failure a GPU fault, an out-of-memory
kill, or the desktop restarting the engine produces.

`job_runner._is_engine_unreachable_exc` (`apps/api/app/services/scheduler/job_runner.py:63`)
counts only `httpx.ConnectError`, `httpx.TimeoutException` and
`EngineUnreachableError` as "not the part's fault". When the engine
process dies *while answering*, httpx raises `RemoteProtocolError`
("Server disconnected without sending a response") or `ReadError`
instead. Neither is retried by `EngineManager`'s synthesize retry loop
(`engines.py`, `SYNTH_RETRIES`: it retries only `ConnectError`, 503 and
5xx), neither is tagged `[transient]`, and
each one counts as one of the part's `MAX_ATTEMPTS` (3). The same goes for
a 200 answer that fails schema validation or whose audio ffmpeg can't
decode.

After three such failures on one part, the part is `failed` without the
`[transient]` tag, so `reset_failed_for_engine` never heals it when the
engine comes back. The book stays incomplete until the user presses
retry.

- **Found by:** `tests/chaos/test_engine_faults.py`. Seeds 17, 27 and 31
  ended with a part failed for good after the engine had recovered, with
  `RemoteProtocolError` (27, 31) and a `ValidationError` (17) as the last
  error. Which part a fault lands on depends on timing, so it shows up in
  a few percent of runs.
- **Pinned:** `test_engine_dying_mid_request_is_not_the_chunks_fault`
  (three dropped connections → part `failed`, untagged).
- **Fix direction:** treat `httpx.TransportError` as a whole (that covers
  `RemoteProtocolError`, `ReadError` and `WriteError`) like `ConnectError`,
  both in `EngineManager`'s retry loop and in `_is_engine_unreachable_exc`.
  Garbage answers (schema validation, undecodable audio) are engine-side
  too: at least tag them `[transient]` so they heal.

## F-3: one dead extraction worker breaks every later import

**Severity: high.** Every upload and every library-folder import fails
until Kotoba restarts, and the error the user sees doesn't explain why.

Extraction runs in one module-level `ProcessPoolExecutor`
(`apps/api/app/services/extraction.py`, `init_pool`). When any worker
process dies (the OOM killer; pdfium is C++ and a bad PDF can crash it),
`concurrent.futures` marks the whole pool broken, and nothing in
`extraction.py` replaces it. The book being extracted fails, and so does
**every book after it**, with:

> A child process terminated abruptly, the process pool is not usable anymore

- **Found by:** `tests/chaos/test_worker_death.py`. One `SIGKILL` to one
  worker; the next two uploads both fail.
- **Pinned:** `test_imports_keep_working_after_an_extraction_worker_dies`.
- **Fix direction:** in `_run_extraction_admitted`, catch `BrokenProcessPool`,
  replace the pool (`shutdown_pool` + `init_pool`, under a lock so
  concurrent extractions replace it once) and retry the book once. If it
  breaks the pool again, fail that book with a message that names the file
  ("Kotoba's text reader crashed on this file").
- Side note: the api test suite reuses one pool across tests
  (`tests/conftest.py::_reuse_extraction_pool`). It now also refuses to
  reuse a broken pool, or one dead worker would have failed every later
  test on that xdist worker.

## F-4: a full or read-only disk fails parts for good within seconds

**Severity: medium.** A full disk is ordinary on a laptop, and the
recovery (free space, then press retry for each book) isn't obvious.

When writing a part's audio fails (`OSError`: no space left, permission
denied), `JobRunner.run_job` sends it through the generic "attempts" path:
not engine-side, so untagged and with no backoff. The scheduler then
tries the next parts straight away, so within a few seconds every part it
reaches has used up its three attempts and is `failed` for good. Nothing
retries them once there is room again.

- **Found by:** `scripts/chaos/kill_loop.py`, action `disk_full` (the
  audio folder read-only for 2–6 s). Seed 2 ended with 15 failed parts and
  seed 3 with 21, out of 119 in `paper.pdf`, all `PermissionError` on the
  `.opus.tmp` write. Without `disk_full`, the same loop ended clean.
- **Pinned:** `test_disk_write_failure_does_not_fail_parts_for_good`.
- **Fix direction:** handle a write `OSError` like an unreachable engine:
  keep the part `pending` (or tag it `[transient]`) and back the whole
  queue off for a while, since every other part will fail the same way.
  Telling the user ("Not enough disk space to save audio") would help too.
  The phone already does this for its own storage (`storageRetry` in
  `BookDownloader`).

## F-2: zero-sample engine audio is saved as a part

**Severity: medium.** That sentence is silently missing from the book.

A real engine can return zero samples: `engines/common/server.py` runs
`trim_silence`, which returns `audio[:0]` when nothing is above the
threshold (`engines/common/audio.py:29`), for example when a model's
output is silent. The api accepts `duration_s = 0.0`, the duration guard
marks the part `degraded` (not failed), and `audio_store.write` saves a
135-byte Ogg file with headers and no audio. ffprobe can't read it ("End
of file"), and it is never redone because the part counts as done.

- **Found by:** `tests/chaos/test_engine_faults.py`, fault `empty_wav`;
  9 of the first 20 seeds.
- **Pinned:** `test_empty_engine_audio_is_not_saved_as_a_part`.
- **Fix direction:** reject `duration_s <= 0` / zero samples before
  writing, and count it as a failed attempt. Arguably the engine should
  return a 5xx for it in the first place.

## F-5: a damaged EPUB shows a raw zlib error

**Severity: low.** The user sees "Error -3 while decompressing data:
invalid distance too far back" instead of "This EPUB is damaged".

`EpubReader.read` (`packages/textpipe/textpipe/epub_reader.py:244`)
catches `BadZipFile`, `LargeZipFile`, `OSError`, `EOFError`,
`NotImplementedError` and `RuntimeError` when reading an archive member,
but a damaged deflate stream raises `zlib.error`, which isn't in that
list. It escapes as is, and in non-strict mode the member isn't treated
as empty either, so the whole import fails.

- **Found by:** `tests/chaos/test_corrupt_files.py`; 1 of 40 damaged files.
- **Pinned:** `packages/textpipe/tests/test_chaos_findings.py`.
- **Fix:** add `zlib.error` to the tuple.

## F-6: SIGTERM during an extraction logs unhandled-task errors

**Severity: low.** Only log noise: the book is extracted again on the
next start (`requeue_interrupted_extractions`).

When the api shuts down (the desktop window closing) while a book is
being extracted, `extraction.shutdown_pool()` stops the multiprocessing
Manager under the running extraction task. The task's `progress_queue.put`
then fails, and asyncio logs "Task exception was never retrieved" with
`ConnectionRefusedError` (and `EOFError` from the progress drain thread).

- **Found by:** `scripts/chaos/kill_loop.py` seed 4 (`term_api` right
  after an upload).
- **Fix direction:** cancel and await extraction tasks before
  `shutdown_pool`, or treat a lost Manager during shutdown as a
  cancellation.

## F-7: the OpenAPI schema doesn't describe the errors the api returns

**Severity: low.** It only matters for clients generated from the schema
(none today) and for fuzzing.

schemathesis (`scripts/chaos/api-fuzz.sh`): 92 operations, 3,802
generated requests. **No 500s**: the three "server errors" it reported
were all 502 "engine unreachable", correct with no engine running. The
api log had no tracebacks other than those. What it did find is schema
drift:

- 85 undocumented status codes: 400/404/409/502 are returned but not
  declared.
- 15 responses that "violate the schema": hand-raised 422s carry a string
  `detail` ("unknown engine id", "to must be YYYY-MM-DD"), while FastAPI
  declares `detail` as the validation-error list.
- 22 "valid requests rejected": the models forbid extra fields that the
  schema doesn't say are forbidden.
- 6 "invalid requests accepted": pydantic's lax mode turns `false` into
  `0` for number fields.

Settings validation held up: after the run every setting sat at the edge
of its allowed range, none outside it.

## F-8: `split_long_text` recurses once per piece

**Severity: low, latent.** It isn't reachable through the pipeline in
these tests.

`textpipe.chunk.split_long_text` cuts the first piece at `len/N` (one
piece's worth), then recurses on the rest, so it recurses once per
350-character piece and rescans the remainder each time. That makes it
quadratic, and it raises `RecursionError` from about 170k characters in
one "sentence" (around 3.8k for runs of function words, where the cut
walks back to the start). Measured: 200k characters of `"word "` split
in 3.8 s, 200k of `"$5 "` took 40 s and then hit the recursion limit, and
200k of `"Dr. "` hit it after 9.6 s.

The pipeline only calls it on single sentences, and both sentence
splitters (wtpsplit, and the punkt fallback) broke a 200 KB paragraph
with no punctuation into ordinary sentences first, so the crash needs a
splitter that returns one giant sentence.

- **Found by:** `tests/chaos/test_text_fuzz.py::test_one_huge_sentence_splits_in_time`
  (marked `xfail(strict=False)`, known F-8).
- **Fix direction:** split into `N` pieces iteratively (cut, then continue
  on the right-hand rest in a loop), or recurse on halves.
- **Fixed** in PR #43 (a loop, linear time). One leftover: text of nothing
  but function words ("of the and a to in") was cut into one-word pieces,
  because the cut steps back over such words. It now keeps the even cut.

## F-9: engine word timings aren't sanity-checked

**Severity: low.** It can make the read-along highlight jump.

A word whose end comes before its start, or a timing past the clip, is
stored as is: `timings.compute_words` remaps character ranges but keeps
the times. On the engine side, `server.py`'s `_fit` clamps each time into
`[0, duration]` separately, so an aligner glitch with `e < s` survives
it.

- **Found by:** `tests/chaos/test_engine_faults.py`, fault `bad_timings`.
- **Fix direction:** in `compute_words`, drop or repair words with
  `e < s` or times outside `[0, duration_s]`, and keep the words in order.

## F-10: a control character in a voice id gives a 500

**Severity: low.** Found in the retest of the fixes, by a second
schemathesis run; it was there before them too.

`routers/engines.py::_call_engine` puts the voice id from the URL into
the engine path (`f"/voices/{voice_id}"`) and turns `httpx.HTTPError`
into a 502. A voice id with a control character (`DELETE
/api/engines/kokoro/voices/a%08b`) makes httpx raise `httpx.InvalidURL`,
which is not an `HTTPError`, so the request ends in a 500 with a
traceback in the log. The same helper serves the other voice routes.

- **Fix direction:** validate voice ids (the engines' own ids are plain
  `[A-Za-z0-9_-]`) and answer 404/422, and quote the id when it goes into
  the engine path, so `..`, `?` or `#` can't change which engine route it
  reaches.

---

## Real books and long sessions

Second round (2026-12-15), on `chaos-testing`, looking for edge cases
that small generated books don't have.

**A corpus of real books** (`just chaos-corpus [jobs]`).
`scripts/chaos/fetch_corpus.py` downloads a seeded, repeatable sample of
public-domain books into `~/.cache/kotoba-corpus/`: 169 Project Gutenberg
EPUBs in 14 languages, 25 Internet Archive PDFs (mostly old scans with
OCR text) and 12 arXiv papers, 353 MB in all. `scripts/chaos/corpus_run.py`
imports each one through `textpipe.pipeline.run` in its own process
(pinned to a slice of the CPU, so parallel runs don't slow each other)
and checks the result:

- no crash, no hang (600 s), no more than 4 GB of memory
- text and chapters were found; no chunk over the engine's 300 characters
  (after normalizing) and no empty chunk
- every chunk's text matches the source text it points at, and no word
  is split by a space that isn't in the source
- every sentence is spoken once, in order
- softer signs: repeated blocks (running headers), page numbers, very long
  chapter titles, `�` or mojibake, the language Gutenberg gives
  against the one detected

Result: **206 of 206 imported**, no crash, no timeout, nothing over the
engine limit, no empty chunk, nothing spoken twice or skipped. Median
33 s and 2.1 GB a book (with 2 at once on this CPU). The hard issues
were F-12 (32 books) and F-14 (3 books). Softer signs: 63 books with
repeated short blocks (running headers in scans, and poems' repeated
source lines in Gutenberg books), 6 with page numbers in the text, and 4
chapter titles over 200 characters (scanned contents pages fused into one
heading; titles aren't spoken, so they only look odd in the table of
contents).

**A random user session** (`apps/api/tests/chaos/test_state_machine.py`,
part of `just chaos`). Like a hypothesis state machine: 70 random steps a
seed (`CHAOS_STEPS`), over upload, trash, restore, re-extract, queue,
dequeue, reorder, voice and speed changes, title/author edits (unicode,
200 characters), position, bookmarks, collections, exports started and
cancelled, and the audio mode, against the api with the fake engine. A
model of what should be true is checked after every step (library and
trash, settings, bookmarks, collections and counts, queue positions
0..n-1 with no trashed or repeated books, no 5xx), and every 25 steps it
waits for everything to settle and checks every book's audio. A failure
prints the step log and `CHAOS_SEED=<n> CHAOS_SEEDS=1` to replay it.

Result: 24 seeds clean. With `CHAOS_STRICT=1`, 3 of 24 fail, all on
F-11.

## F-11: a stopped export leaves its part `synthesizing`

**Severity: low.** Found by the session test.

An export synthesizes the parts it is missing itself
(`export._synthesize_at_native_speed`). It sets the part to
`synthesizing` first, and if the export is cancelled or the engine fails
mid-part, nothing sets it back. `reconcile` leaves `synthesizing` rows
alone while the api runs, so the part shows as in progress until the
next restart. It heals: queueing the book makes it again, and a second
export works, so the harm is a wrong status.

- **Pinned:** `test_an_export_that_stops_mid_part_does_not_leave_it_synthesizing`
  (cancelled, and engine down).
- **Fix direction:** put the part back to `pending` (or what it was) in an
  `except`/`finally` around the synthesis, unless it was saved.
- **Fixed** in PR #43, with two leftovers the session test then found:
  - An export lists its missing parts once, at the start, so it re-made
    parts the queue had finished since, and cancelled there it marked a
    part `pending` with its audio on disk. It now skips those, and a
    stopped export records audio that landed.
  - A part dropped because its book went to the trash kept its
    `synthesizing` mark after a restore. The job now takes it back.

## F-12: the sentence splitter cuts words in two

**Severity: medium.** Found by the corpus run: 22 of 169 Gutenberg books
(in English, Dutch, French, Italian and Swedish) and 10 of 25 scanned
PDFs.

The sentence splitter (wtpsplit) sometimes ends a sentence inside a
word, and the chunker joins the pieces with a space, so the engine reads
two half-words: "tips taff" for *tipstaff*, "department al",
"present lie", "Chambre uil", "Cruso e's". Dialect spellings are hit most
("fight in’", "plant in’", "land it wi'"), and one book has 74 (a
surname, "Drew itt"). In the scans some of the hits are OCR noise, and
a few are false alarms where the source itself ran two words together.

- **Pinned:** `test_a_sentence_never_ends_inside_a_word` (textpipe).
- **Fix direction:** after splitting, move a boundary that falls between
  two letters with no space or punctuation between them to the nearest
  word edge (or merge the two sentences).

## F-13: Gutenberg "back" links are read aloud

**Severity: low.** Found by the corpus run.

Gutenberg EPUBs put each large illustration on its own page that ends
with `<a href="...#fig" title="back">back</a>`. Kotoba reads every one
as a line of text: "back", 60 times in one book (pg46274).

- **Pinned:** `test_an_image_page_back_link_is_not_read_aloud` (textpipe).
- **Fixed:** a link titled and reading "back", to a place in the book, is
  dropped when it is all the text its parent has. A count over the corpus
  found these links in 21 of the 169 Gutenberg books, up to 226 in one.

## F-14: a scanned PDF can take 4.5 to 6.8 GB to import

**Severity: medium.** Found by the corpus run.

Three scanned PDFs (7 to 15 MB, ~280 pages) peaked at 5.7, 6.8 and
4.6 GB in one extraction process, and the slowest took 340 s. The median
book needs 2.1 GB, most of it the ONNX sentence splitter. The api runs
four extraction workers, so a few scans at once could take a 16 GB
machine down.

**Cause:** `pdf_heuristic.extract_document` kept every page open until the
end, and pdfium holds an open page's decoded images. Memory grew with
every page rendered for OCR.

- **Fixed:** each page is closed as soon as it has been read. The three
  scans now peak at 1.2, 1.4 and 1.2 GB, in about the same time. The
  extraction result of 24 PDFs (compared with OCR off) is exactly the same.
- **Test:** `test_pdf_pages_are_closed_as_they_are_read` (textpipe).

---

## What held up

- **Kills, restarts and a stalled engine** (`just chaos-kill`): `SIGKILL`
  and `SIGTERM` on the api, `SIGKILL` and `SIGSTOP` on the engine, and
  killing the api mid-extraction. Every interrupted extraction was redone,
  every queued book finished, there were no `.tmp` leftovers, SQLite
  `integrity_check` stayed ok, and every ready part's audio decoded and
  matched its sidecar. The only problems were F-4 (in the runs that
  included `disk_full`) and F-6.

  **Correction (same day):** in the first runs, a fake engine left over
  from a manual test held the engine port. Every engine "restart" failed
  to bind, so the engine kills and pauses hit nothing, while the api kills,
  extraction kills and `disk_full` rounds were real. The kill loop now
  refuses to start when its ports are taken, and flags a restart that
  can't bind. Redone on the unfixed code (2 runs, 60 rounds of engine
  kills and pauses plus api kills): no problems, but 12 and 16
  `RemoteProtocolError`s ("Server disconnected without sending a
  response"), F-1's trigger, just never three times on the same part.
- **The real engine** (`just chaos-kill-real`): the same loop against the
  real Kokoro engine (CPU, one instance, run as the desktop app runs it),
  on the fixes branch. 2 runs, 60 rounds including 6 `disk_full` and real
  engine kills and pauses, about 580 real syntheses: no problems, every
  book finished. The few `degraded` parts are short headings that the
  duration guard flags, as expected.
- **Racing requests** (`tests/chaos/test_races.py`): 72 runs (12 seeds × 6
  scenarios), all clean:
  - deleting and restoring a book mid-generation (nothing new starts for
    a trashed book)
  - three voice changes at once mid-generation (the book finishes in the
    final voice)
  - 40 random queue/dequeue/reorder/batch calls at once (positions stay
    0..n-1 and match `/api/generation`)
  - re-extracting mid-generation
  - 20 position updates at once
  - an export while its book is deleted (the job ends; no temp files)
- **Damaged files** (`tests/chaos/test_corrupt_files.py`): 64 damaged
  PDFs/EPUBs (truncated, flipped bytes, zeroed and duplicated ranges, lost
  xref, missing/garbled/empty members, 50,000-deep nesting, a 100 KB
  unpunctuated paragraph). No crash, no hang, no runaway memory. Outcomes
  were a usable book, `PdfiumError` or `EpubError`, except F-5.
- **Generated text** (`tests/chaos/test_text_fuzz.py`): `normalize`
  spans always tile the normalized text and stay inside the source,
  `map_norm_to_src` stays in range, sentence spans are ordered and
  trimmed, `split_long_text` tiles and respects `max_len`, and the
  cleaning stages never raise. That's 300 examples each, over messy
  tokens (abbreviations, numbers, currencies, regnal numerals, URLs,
  soft hyphens, zero-width and RTL marks, ligatures, CJK, emoji).
- **Phone downloader** (`apps/mobile/test_chaos/`): 180 seeds of a 30-part
  download through a link that drops, times out, fills the phone's
  storage, switches between bundle and per-part requests, pauses and
  resumes, and restarts the app. After the storm every download finished,
  with every part saved byte-exact and no temp files.
- **Desktop phone dialer** (`apps/desktop/test-chaos/`): 60 seeds of the
  real dialer, over real TCP + TLS, against a fake phone that swallows
  connections, resets them, uses them and disappears. The pool never
  exceeded its 8-socket limit, always got back to 2 idle sockets once the
  phone behaved, and `stop()` closed every socket.
- **Engine faults the scheduler already handles:** 503s, 500s, refused
  connections, timeouts and slow answers all healed without help (besides
  F-1 and F-2).

## Observations (not bugs)

- **Extraction memory and speed:** an extraction worker holds about
  1.2 GB (the ONNX sentence splitter), and the api runs four. A 200 KB
  paragraph pushes one worker to 2.1 GB and takes about 45 s on this CPU,
  punctuated or not, and time grows linearly (800 KB: 172 s). Capping a
  worker's address space at 3 GB (`RLIMIT_AS`) makes ONNX abort, because
  it reserves far more than it touches.
- **A hung engine holds a part for up to 30 minutes:** `/synthesize` has
  an 1800 s timeout (long Zonos chapters need it). In the kill loop an
  engine paused for up to 8 s recovered fine, but a GPU hang would hold
  its parts for the full 30 minutes before they move on.
- **`normalize` isn't idempotent** (`"www.0"` → `"0"` → `"zero"`).
  Nothing relies on that (the api compares `normalize(text)` once against
  the stored normalized text), so it's not a bug.
- **`NormalizedText`'s docstring** promises non-empty spans, but a
  removed token (`"*"`) gives a zero-length span. `map_norm_to_src`
  already handles that case; only the docstring is wrong.

## How to run it again

| Command | What | Time |
|---|---|---|
| `just chaos [seeds]` | levels 1, 2, 4, 5 plus the dead-worker check: api, textpipe, phone (needs `flutter` on PATH), dialer | ~4 min at 20 |
| `just chaos-kill [rounds] [seed]` | level 3, the real-process kill loop | ~3 min at 30 |
| `just chaos-api-fuzz [examples]` | schemathesis on every endpoint | ~3 min at 40 |
| `just chaos-kill-real [rounds] [seed]` | the kill loop against the real Kokoro engine | ~10 min at 30 |
| `just chaos-corpus [jobs]` | downloads ~350 MB of real books once, then imports each and checks it | ~1 h at 2 |

- `CHAOS_SEED=<n>` replays a run. In the engine-fault and race tests,
  several requests run at once, so which part a fault hits can vary
  between replays of the same seed; the failure message prints the fault
  log.
- `CHAOS_STRICT=1` makes known findings fail the run too.
- The kill loop keeps its temp folder (`/tmp/kotoba-chaos-*`) with
  `api.log`, `engine.log` and `report.json`.
