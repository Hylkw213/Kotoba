## Data and storage

```
data/app.sqlite                      documents, chunk_audio, jobs, settings, collections,
                                     bookmarks, book_references, words, ...
data/docs/<id>/source.<ext>          pdf, epub, mobi, docx, md or txt
data/docs/<id>/text.json             chapters, blocks, sentences
data/docs/<id>/chunks.json           TTS-ready chunks + per-chunk text_hash
data/docs/<id>/reference.json        the translation beside it, for a book being learned
data/docs/<id>/images/               deduplicated, size-capped
data/docs/<id>/audio/<engine>/<voice>/<speed>/<chunk>.opus + .json [+ .webm]
data/docs/<id>/exports/<export_id>.m4b|.mp3
data/learning/dictionaries/          one SQLite file per pair of languages
data/learning/clips/                 words and sentences said out loud
models/hf/                           shared Hugging Face cache
```

### Which store answers which question

The cache's ground truth is the **sidecar file**, not the database: a
chunk is ready when its `.json` exists and its stored `text_hash` matches
the chunk's current hash. The `chunk_audio` table holds the states a file
cannot express — `synthesizing`, `failed`, `degraded`, attempt counts — and
is never trusted for readiness, because it can be stale after a crash
(ADR 4).

The practical consequences are worth stating plainly: re-extracting a
document invalidates exactly the chunks whose text changed, with no
invalidation pass; a crash mid-synthesis self-heals on the next tick; and
audio is keyed by `(engine, voice, speed)`, so switching voice does not
destroy the old voice's cache. In practice the speed is always `1.0`: the
server only produces base-speed audio and the player applies the
document's speed itself (ADR 24). Other speed directories are leftovers
from before that.

### The schema as documentation

`apps/api/app/schema.sql` carries a comment per column explaining why it
exists, what maintains it, and which migration added it. It is the single
most information-dense file in the repository and the right place to start
when a behaviour seems arbitrary — several of the decision records here are
transcriptions of those comments. Migrations are hand-written against
`PRAGMA user_version`, with `schema.sql` always holding the full current
shape (ADR 14).

### Reading and writing

The api has two connections to the database: a read-only one that everything
shares, and one for writing that is only reachable through
`Database.transaction()` (`apps/api/app/db.py`), one transaction at a time.
A change that fails or is cancelled halfway is never saved. The rules are in
ADR 14.
