"""backfill_normalization_fixes: fixes stored normalized_text, re-hashes, stales audio."""

import asyncio
import hashlib
import json

from app.services import audio_store, book_checks, chunk_store, mixed_voices, pronunciation, startup_repairs
from tests.dbwrite import write

H = lambda s: hashlib.sha256(s.encode()).hexdigest()  # noqa: E731
PH = pronunciation.chunk_hash


def _chunk(cid, nt):
    return {"id": cid, "index": 0, "text": nt, "normalized_text": nt, "text_hash": H(nt)}  # plain hash, as old extractions wrote it


def _audio(doc_id, chunk):
    d = audio_store.chunk_audio_dir(doc_id, "kokoro", "af", audio_store.BASE_SPEED)
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{chunk['id']}.opus").write_bytes(b"opus")
    (d / f"{chunk['id']}.json").write_text(json.dumps({"text_hash": chunk["text_hash"]}))


async def test_backfill_normalization_fixes(client, data_dir):
    db = client.app.state.db
    doc_id = "doc-apos"
    doc_dir = data_dir / "docs" / doc_id
    doc_dir.mkdir(parents=True)
    bad = _chunk("c0", "buy Nasserʼs body")
    good = _chunk("c1", "Nothing odd here.")
    quoted = _chunk("c2", "songs like \u02bbI Can\u2019t Look\u02bc, in A Cup")
    (doc_dir / "chunks.json").write_text(json.dumps([bad, good, quoted]))
    await write(
        db,
        "INSERT INTO documents (id, title, filename, status, created_at) "
        "VALUES (?, 't', 't.epub', 'ready', '2024-01-01T00:00:00Z')", (doc_id,)
    )
    old_bad_chunk = dict(bad)
    _audio(doc_id, bad)
    _audio(doc_id, good)

    assert await startup_repairs.backfill_normalization_fixes(db, data_dir / "docs") == 2

    chunks = json.loads((doc_dir / "chunks.json").read_text())
    assert chunks[0]["normalized_text"] == "buy Nasser’s body"
    assert chunks[0]["text"] == "buy Nasserʼs body"  # displayed text untouched
    assert chunks[0]["text_hash"] == PH("buy Nasser’s body")
    assert chunks[1] == {**good, "language": None}
    assert chunks[2]["normalized_text"] == "songs like \u2018I Can\u2019t Look\u2019, in A Cup"
    assert chunks[2]["text_hash"] == PH(chunks[2]["normalized_text"])

    # Old audio for the changed chunk is stale; the other chunk's is untouched.
    args = (doc_id, "kokoro", "af", audio_store.BASE_SPEED)
    assert audio_store.status(chunks[1], *args) == "ready"
    assert audio_store.status(chunks[0], *args) == "pending"
    assert not audio_store.opus_path(*args, "c0").exists()
    assert audio_store.opus_path(*args, "c1").exists()
    assert old_bad_chunk["text_hash"] != chunks[0]["text_hash"]

    # Second run: no-op, file untouched.
    before = (doc_dir / "chunks.json").read_text()
    assert await startup_repairs.backfill_normalization_fixes(db, data_dir / "docs") == 0
    assert (doc_dir / "chunks.json").read_text() == before


async def test_backfill_regnal_and_pronunciation_version(client, data_dir):
    db = client.app.state.db
    doc_id = "doc-regnal"
    doc_dir = data_dir / "docs" / doc_id
    doc_dir.mkdir(parents=True)
    regnal = _chunk("r0", "Abbas II Hilmi ruled Egypt.")
    name_only = _chunk("r1", "Then Abbas arrived in Cairo.")  # audio changes, text doesn't
    plain = _chunk("r2", "The dog barked at the moon.")
    war = _chunk("r3", "World War II ended; Chapter IV began. I went home.")
    (doc_dir / "chunks.json").write_text(json.dumps([regnal, name_only, plain, war]))
    await write(
        db,
        "INSERT INTO documents (id, title, filename, status, created_at) "
        "VALUES (?, 't', 't.epub', 'ready', '2024-01-01T00:00:00Z')", (doc_id,)
    )
    for c in (regnal, name_only, plain, war):
        _audio(doc_id, c)

    assert await startup_repairs.backfill_normalization_fixes(db, data_dir / "docs") == 3

    chunks = json.loads((doc_dir / "chunks.json").read_text())
    assert chunks[0]["normalized_text"] == "Abbas the Second Hilmi ruled Egypt."
    assert chunks[1]["normalized_text"] == name_only["normalized_text"]
    assert chunks[1]["text_hash"] == PH(name_only["normalized_text"]) != H(name_only["normalized_text"])
    assert chunks[2] == {**plain, "language": None}  # untouched: no name, no numeral -> audio kept
    assert chunks[3]["normalized_text"] == "World War Two ended; Chapter Four began. I went home."

    args = (doc_id, "kokoro", "af", audio_store.BASE_SPEED)
    assert [audio_store.status(c, *args) for c in chunks] == ["pending", "pending", "ready", "pending"]

    before = (doc_dir / "chunks.json").read_text()
    assert await startup_repairs.backfill_normalization_fixes(db, data_dir / "docs") == 0
    assert (doc_dir / "chunks.json").read_text() == before


def test_pronunciation_non_ascii_names():
    from app.services import pronunciation as p

    assert p._name_version("Then Abbas arrived") == 1  # ASCII list: generation 1, unchanged
    assert p._name_version("President Erdoğan spoke.") == p.PRONUNCIATION_VERSION == 2
    assert p._name_version("Öcalan was held.") == 2
    assert p._name_version("Dinner at the café.") == 0  # not capitalised
    assert p._name_version("The dog barked.") == 0
    assert p.chunk_hash("Then Abbas arrived") == PH("Then Abbas arrived")
    import hashlib

    assert p.chunk_hash("Erdoğan") == hashlib.sha256("Erdoğan\0pron2".encode()).hexdigest()
    assert p.chunk_hash("Abbas") == hashlib.sha256("Abbas\0pron1".encode()).hexdigest()


async def test_backfill_dashes(client, data_dir):
    db = client.app.state.db
    doc_id = "doc-dash"
    doc_dir = data_dir / "docs" / doc_id
    doc_dir.mkdir(parents=True)

    def old(cid, text, nt):
        return {"id": cid, "index": 0, "text": text, "normalized_text": nt, "text_hash": H(nt)}

    pic = old("d0", "reverse Sykes–Picot now", "reverse Sykes, Picot now")
    yrs = old("d1", "from 1914–1918 war", "from nineteen fourteen, nineteen eighteen war")
    spaced = old("d2", "peacemakers – from King", "peacemakers ,  from King")
    plain = _chunk("d3", "Nothing odd here.")
    (doc_dir / "chunks.json").write_text(json.dumps([pic, yrs, spaced, plain]))
    await write(
        db,
        "INSERT INTO documents (id, title, filename, status, created_at) "
        "VALUES (?, 't', 't.epub', 'ready', '2024-01-01T00:00:00Z')", (doc_id,)
    )
    for c in (pic, spaced, plain):
        _audio(doc_id, c)

    # spaced: stored text already matches normalize(); only its hash is the old plain one
    n = await startup_repairs.backfill_normalization_fixes(db, data_dir / "docs")
    chunks = json.loads((doc_dir / "chunks.json").read_text())
    assert chunks[0]["normalized_text"] == "reverse Sykes-Picot now"
    assert chunks[0]["text_hash"] == PH("reverse Sykes-Picot now")
    assert chunks[0]["text"] == "reverse Sykes–Picot now"
    assert chunks[1]["normalized_text"] == "from nineteen fourteen to nineteen eighteen war"
    assert chunks[2]["normalized_text"] == "peacemakers ,  from King"
    assert chunks[3] == {**plain, "language": None}
    assert n >= 2
    args = (doc_id, "kokoro", "af", audio_store.BASE_SPEED)
    assert audio_store.status(chunks[0], *args) == "pending"
    assert audio_store.status(chunks[3], *args) == "ready"

    before = (doc_dir / "chunks.json").read_text()
    assert await startup_repairs.backfill_normalization_fixes(db, data_dir / "docs") == 0
    assert (doc_dir / "chunks.json").read_text() == before


async def test_backfill_gives_a_dutch_book_its_numbers_back(client, data_dir):
    """Chunks stored before chunks recorded their language had numbers
    spelled out in English whatever the book's language. A Dutch book's are
    re-normalized (numbers left for the voice model to read in Dutch); the
    English fixes no longer touch it."""
    db = client.app.state.db
    doc_id = "doc-nl"
    doc_dir = data_dir / "docs" / doc_id
    doc_dir.mkdir(parents=True)
    src = "Om 7:45 vertrok Hendrik VIII met 23 reizigers."
    old = {"id": "n0", "index": 0, "text": src, "text_hash": "x",
           "normalized_text": "Om seven forty-five vertrok Hendrik the Eighth met twenty-three reizigers."}
    plain = _chunk("n1", "Het regende.")
    (doc_dir / "chunks.json").write_text(json.dumps([old, plain]))
    await write(
        db,
        "INSERT INTO documents (id, title, filename, status, created_at, language) "
        "VALUES (?, 't', 't.epub', 'ready', '2024-01-01T00:00:00Z', 'nl')", (doc_id,)
    )
    _audio(doc_id, plain)

    assert await startup_repairs.backfill_normalization_fixes(db, data_dir / "docs") == 1  # n1 only gains its language
    chunks = json.loads((doc_dir / "chunks.json").read_text())
    assert chunks[0]["normalized_text"] == src
    assert chunks[0]["language"] == "nl"
    assert chunks[1]["language"] == "nl"
    assert audio_store.status(chunks[1], doc_id, "kokoro", "af", audio_store.BASE_SPEED) == "ready"

    before = (doc_dir / "chunks.json").read_text()
    assert await startup_repairs.backfill_normalization_fixes(db, data_dir / "docs") == 0
    assert (doc_dir / "chunks.json").read_text() == before


async def test_backfill_numbers_next_to_letters(client, data_dir):
    db = client.app.state.db
    doc_id = "doc-glued"
    doc_dir = data_dir / "docs" / doc_id
    doc_dir.mkdir(parents=True)

    def old(cid, text, nt):
        return {"id": cid, "index": 0, "text": text, "normalized_text": nt, "text_hash": PH(nt), "language": "en"}

    water = old("g0", "drink H2O now", "drink Htwo O now")
    apart = old("g1", "drink 2 cups, 5pm on", "drink two cups, five pm on")
    (doc_dir / "chunks.json").write_text(json.dumps([water, apart]))
    await write(
        db,
        "INSERT INTO documents (id, title, filename, status, created_at) "
        "VALUES (?, 't', 't.epub', 'ready', '2024-01-01T00:00:00Z')", (doc_id,)
    )
    for c in (water, apart):
        _audio(doc_id, c)

    assert await startup_repairs.backfill_normalization_fixes(db, data_dir / "docs") == 1
    chunks = json.loads((doc_dir / "chunks.json").read_text())
    assert chunks[0]["normalized_text"] == "drink H two O now"
    assert chunks[1] == apart
    args = (doc_id, "kokoro", "af", audio_store.BASE_SPEED)
    assert [audio_store.status(c, *args) for c in chunks] == ["pending", "ready"]
    assert await startup_repairs.backfill_normalization_fixes(db, data_dir / "docs") == 0


async def test_backfill_reads_money_and_fractions_right(client, data_dir):
    """Books extracted before `clean.nfkc` kept "2½" have "21⁄2" as text."""
    doc_dir = data_dir / "docs" / "doc-money"
    doc_dir.mkdir(parents=True)

    def old(cid, text, nt, language):
        return {"id": cid, "index": 0, "text": text, "normalized_text": nt, "text_hash": H(nt), "language": language}

    chunks = [
        old("m0", "Add 21⁄2 cups.", "Add twenty-one⁄two cups.", "en"),
        old("m1", "It cost $5M.", "It cost five dollars M.", "en"),
        old("m2", "Cuesta £5.", "Cuesta £5.", "es"),
    ]
    (doc_dir / "chunks.json").write_text(json.dumps(chunks))
    db = client.app.state.db
    await write(
        db,
        "INSERT INTO documents (id, title, filename, status, created_at) "
        "VALUES ('doc-money', 't', 't.epub', 'ready', '2024-01-01T00:00:00Z')",
    )
    await startup_repairs.backfill_normalization_fixes(db, data_dir / "docs")
    stored = json.loads((doc_dir / "chunks.json").read_text())
    assert [c["normalized_text"] for c in stored] == ["Add two and a half cups.", "It cost five million dollars.", "Cuesta £5."]
    assert await startup_repairs.backfill_normalization_fixes(db, data_dir / "docs") == 0


async def test_a_book_in_order_is_read_once(client, data_dir, monkeypatch):
    """Reading every book at every start took seconds with a big library. A
    book that changed since, or a rule that did, is still looked at."""
    db, docs = client.app.state.db, data_dir / "docs"
    path = docs / "doc-once" / "chunks.json"
    path.parent.mkdir(parents=True)
    fine = {**_chunk("c0", "Nothing odd here."), "language": "en"}
    path.write_text(json.dumps([fine]))
    await write(
        db,
        "INSERT INTO documents (id, title, filename, status, created_at) "
        "VALUES ('doc-once', 't', 't.epub', 'ready', '2024-01-01T00:00:00Z')",
    )
    looked = []

    async def in_this_process(fn, *args):
        looked.append(args)
        return fn(*args)

    monkeypatch.setattr(book_checks, "run", in_this_process)

    async def run():
        looked.clear()
        return await startup_repairs.backfill_normalization_fixes(db, docs), len(looked)

    assert await run() == (0, 1)
    assert await run() == (0, 0)

    # A restored or older book under the same name.
    path.write_text(json.dumps([_chunk("c0", "buy Nasserʼs body")]))
    assert await run() == (1, 1)
    assert await run() == (0, 1)  # what was just written is checked once
    assert await run() == (0, 0)

    monkeypatch.setattr(startup_repairs, "_rules", lambda: "a newer textpipe")
    assert await run() == (0, 1)
    assert await run() == (0, 0)

    # Damaged, or unknown rules (no source to read): look, as always.
    (docs / ".checked-chunks.json").write_text("[]")
    assert await run() == (0, 1)
    monkeypatch.setattr(startup_repairs, "_rules", lambda: None)
    assert await run() == (0, 1)
    assert await run() == (0, 1)


async def test_a_title_like_the_file_name_is_read_once(client, data_dir, monkeypatch):
    db, docs = client.app.state.db, data_dir / "docs"
    text = docs / "doc-title" / "text.json"
    text.parent.mkdir(parents=True)
    text.write_text(json.dumps({"title": "Emma"}))
    await write(
        db,
        "INSERT INTO documents (id, title, filename, status, created_at) "
        "VALUES ('doc-title', 'Emma', 'Emma.epub', 'ready', '2024-01-01T00:00:00Z')",
    )
    asked = []
    real = startup_repairs.resolve_title
    monkeypatch.setattr(startup_repairs, "resolve_title", lambda *a: asked.append(a) or real(*a))
    for _ in range(3):
        assert await startup_repairs.backfill_titles(db, docs) == 0
    assert len(asked) == 1
    # The file was renamed: its text may have a better title than the new name.
    await write(db, "UPDATE documents SET title = 'emma-1815', filename = 'emma-1815.epub' WHERE id = 'doc-title'")
    assert await startup_repairs.backfill_titles(db, docs) == 1


async def _one_old_book(db, docs, doc_id="doc-late", active=None):
    path = docs / doc_id / "chunks.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps([_chunk("c0", "buy Nasserʼs body")]))
    await write(
        db,
        "INSERT INTO documents (id, title, filename, status, created_at, last_active_at) "
        "VALUES (?, 't', 't.epub', 'ready', '2024-01-01T00:00:00Z', ?)", (doc_id, active),
    )
    return path


async def test_a_book_changed_while_it_was_checked_is_left_alone(client, data_dir, monkeypatch):
    """It runs while the app is in use: the user's own change wins."""
    db, docs = client.app.state.db, data_dir / "docs"
    path = await _one_old_book(db, docs)
    real = startup_repairs._repair_sync

    async def changed_meanwhile(fn, *args):
        found = real(*args)
        path.write_text(json.dumps([_chunk("c0", "read in again meanwhile, by the user")]))
        return found

    monkeypatch.setattr(book_checks, "run", changed_meanwhile)
    told = []
    assert await startup_repairs.backfill_normalization_fixes(db, docs, on_changed=told.append) == 0
    assert "read in again meanwhile" in path.read_text() and told == []


async def test_the_book_last_read_is_checked_first(client, data_dir):
    db, docs = client.app.state.db, data_dir / "docs"
    await _one_old_book(db, docs, "doc-a")
    await _one_old_book(db, docs, "doc-b", "2025-01-01T00:00:00Z")
    await _one_old_book(db, docs, "doc-c", "2026-01-01T00:00:00Z")
    told = []
    await startup_repairs.backfill_normalization_fixes(db, docs, on_changed=told.append)
    assert told == ["doc-c", "doc-b", "doc-a"]


async def test_the_app_opens_before_the_books_are_checked(data_dir, monkeypatch):
    """A big library's check takes half a minute after an update."""
    from app.main import app

    started = asyncio.Event()

    async def never_done(*_args, **_kwargs):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(startup_repairs, "backfill_normalization_fixes", never_done)
    async with asyncio.timeout(20), app.router.lifespan_context(app):
        await started.wait()


async def test_a_book_being_read_in_is_left_alone(client, data_dir):
    db, docs = client.app.state.db, data_dir / "docs"
    path = await _one_old_book(db, docs)
    before = path.read_text()
    await write(db, "UPDATE documents SET status = 'extracting'")
    assert await startup_repairs.backfill_normalization_fixes(db, docs) == 0
    assert path.read_text() == before


async def test_closing_halfway_forgets_nothing(client, data_dir, closing_pool):
    db, docs = client.app.state.db, data_dir / "docs"
    for i in range(3):
        path = await _one_old_book(db, docs, f"doc-{i}", f"2025-01-0{i + 1}T00:00:00Z")
        path.write_text(json.dumps([{**_chunk("c0", "Nothing odd here."), "language": "en"}]))
    await startup_repairs.backfill_normalization_fixes(db, docs)
    (docs / "doc-2" / "chunks.json").write_text(json.dumps([_chunk("c0", "Changed since.")]))

    closing_pool()
    await startup_repairs.backfill_normalization_fixes(db, docs)
    known = json.loads((docs / ".checked-chunks.json").read_text())["files"]
    assert set(known) >= {"doc-0", "doc-1"}


async def test_a_book_that_takes_its_worker_down_does_not_stop_the_others(client, data_dir, monkeypatch, caplog):
    db, docs = client.app.state.db, data_dir / "docs"
    await _one_old_book(db, docs, "doc-bad", "2026-01-01T00:00:00Z")  # checked first
    good = await _one_old_book(db, docs, "doc-good", "2025-01-01T00:00:00Z")

    async def run(fn, path, *args):
        if path.parent.name == "doc-bad":
            raise book_checks.NoAnswer("its worker died")
        return fn(path, *args)

    monkeypatch.setattr(book_checks, "run", run)
    assert await startup_repairs.backfill_normalization_fixes(db, docs) == 1
    assert "Nasser’s" in json.loads(good.read_text())[0]["normalized_text"]
    assert "doc-bad" in caplog.text
    # It wasn't checked, so it isn't kept as in order.
    await startup_repairs.backfill_normalization_fixes(db, docs)
    assert set(json.loads((docs / ".checked-chunks.json").read_text())["files"]) == {"doc-good"}


async def test_closing_kotoba_stops_the_repair(client, data_dir, closing_pool):
    db, docs = client.app.state.db, data_dir / "docs"
    await _one_old_book(db, docs, "doc-a")
    await _one_old_book(db, docs, "doc-b")
    calls = closing_pool()
    assert await startup_repairs.backfill_normalization_fixes(db, docs) == 0
    assert len(calls) == 1
    assert not (docs / ".checked-chunks.json").exists(), "neither was found in order"


async def _with_a_mix(db, docs, doc_id):
    """`_one_old_book` with a kept part, whose audio and row are of the text it has now."""
    path = await _one_old_book(db, docs, doc_id)
    [chunk] = json.loads(path.read_text())
    folder = audio_store.chunk_audio_dir(doc_id, "kokoro", "af_heart", audio_store.BASE_SPEED)
    folder.mkdir(parents=True)
    (folder / "c0.opus").write_bytes(b"x")
    (folder / "c0.json").write_text(json.dumps({"text_hash": chunk["text_hash"], "duration_s": 1.0}))
    (path.parent / "audio" / "mix.json").write_text(json.dumps({"parts": {"c0": ["kokoro", "am_adam"]}}))
    await mixed_voices.settle_doc(db, doc_id)
    assert await _ready(db, doc_id) == ["c0"]
    return path


async def _ready(db, doc_id):
    rows = await db.execute_fetchall("SELECT chunk_id FROM chunk_audio WHERE doc_id = ? AND status = 'ready'", (doc_id,))
    return [r["chunk_id"] for r in rows]


async def _in_this_process(fn, *args):
    return fn(*args)


async def test_a_changed_part_of_a_book_with_more_voices_is_not_ready_any_more(client, data_dir, monkeypatch):
    """Going on with those books is done before this repair at a start."""
    db, docs = client.app.state.db, data_dir / "docs"
    monkeypatch.setattr(book_checks, "run", _in_this_process)
    await _with_a_mix(db, docs, "doc-a")
    ready_when_told = []

    async def look(doc_id):
        ready_when_told.append(await _ready(db, doc_id))

    tasks = []
    await startup_repairs.backfill_normalization_fixes(db, docs, on_changed=lambda d: tasks.append(asyncio.create_task(look(d))))
    await asyncio.gather(*tasks)
    assert ready_when_told == [[]], "before the scheduler looks for what to make"

    # One that can't be checked doesn't stop the others.
    await _with_a_mix(db, docs, "doc-b")
    await _with_a_mix(db, docs, "doc-c")
    real, told = mixed_voices.settle_doc, []

    async def fails(db, doc_id):
        if doc_id == "doc-b":
            raise OSError("a disk error")
        await real(db, doc_id)

    monkeypatch.setattr(mixed_voices, "settle_doc", fails)
    assert await startup_repairs.backfill_normalization_fixes(db, docs, on_changed=told.append) == 2
    assert sorted(told) == ["doc-b", "doc-c"] and await _ready(db, "doc-c") == []


async def test_rows_written_from_the_old_text_meanwhile_are_seen(client, data_dir):
    """Going on with a book at a start checks its rows too, maybe just before
    its text is repaired."""
    db, docs = client.app.state.db, data_dir / "docs"
    path = await _with_a_mix(db, docs, "doc-a")
    row = tuple((await db.execute_fetchall("SELECT * FROM chunk_audio WHERE doc_id = 'doc-a'"))[0])
    await write(db, "DELETE FROM chunk_audio WHERE doc_id = 'doc-a'")
    async with mixed_voices._row_lock("doc-a"):  # it has read the old text
        path.write_text(json.dumps([_chunk("c0", "other text")]))
        chunk_store.invalidate_dir(path.parent)
        check = asyncio.create_task(mixed_voices.settle_doc(db, "doc-a"))
        await asyncio.sleep(0.1)
        await write(db, f"INSERT INTO chunk_audio VALUES ({','.join('?' * len(row))})", row)
    await check
    assert await _ready(db, "doc-a") == []
