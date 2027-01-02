"""`kotoba`: look things up in the running Kotoba app and change them, from a
terminal or a coding agent (ADR 55).

One file, standard library only: the app copies it to
~/.local/share/kotoba/agent/ and puts a small `kotoba` in ~/.local/bin that
runs it with the app's own Python (src/agent/install.js). It talks to the app
over $KOTOBA_SOCKET, which lets through only what src/agent/server.js lists.
For development, KOTOBA_URL (http://127.0.0.1:<port>) reaches an api directly.

Exit codes: 0 done, 1 refused or failed, 2 wrong usage, 3 Kotoba isn't
reachable, 4 the user hasn't allowed changes.
"""

from __future__ import annotations

import argparse
import http.client
import json
import math
import os
import socket
import sys
import unicodedata
from collections.abc import Callable
from typing import Any, NoReturn
from urllib.parse import quote, urlsplit

TIMEOUT_S = 180  # a voice change moves the book's audio first


class Failure(Exception):
    def __init__(self, message: str, code: int = 1) -> None:
        super().__init__(message)
        self.code = code


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str) -> None:
        super().__init__("localhost", timeout=TIMEOUT_S)
        self._path = path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self._path)


NOT_RUNNING = "Kotoba isn't answering. Open the Kotoba app and try again."


def _connection() -> http.client.HTTPConnection:
    url = os.environ.get("KOTOBA_URL")
    if url:
        parts = urlsplit(url)
        if parts.scheme != "http" or not parts.hostname:
            raise Failure("KOTOBA_URL has to look like http://127.0.0.1:8000", 2)
        try:
            port = parts.port or 80
        except ValueError:
            raise Failure("KOTOBA_URL has a port that isn't a number", 2) from None
        return http.client.HTTPConnection(parts.hostname, port, timeout=TIMEOUT_S)
    path = os.environ.get("KOTOBA_SOCKET")
    if not path:
        raise Failure(NOT_RUNNING, 3)
    return _UnixConnection(path)


def _detail(data: Any, status: int) -> str:
    """The api's `detail`: a sentence, or pydantic's list of problems."""
    detail = data.get("detail") if isinstance(data, dict) else None
    if isinstance(detail, list):
        return "; ".join(f"{e.get('loc', ['?'])[-1]}: {e.get('msg')}" for e in detail if isinstance(e, dict))
    return str(detail) if detail else f"Kotoba answered with error {status}"


def call(method: str, *path: str, body: Any = None) -> Any:
    conn = _connection()
    # The api tells an open window about changes made with this header.
    headers = {"accept": "application/json", "x-kotoba-client": "cli"}
    payload = None
    if body is not None:
        payload = json.dumps(body).encode()
        headers["content-type"] = "application/json"
    try:
        conn.request(method, "/api/" + "/".join(quote(p, safe="") for p in path), payload, headers)
        res = conn.getresponse()
        raw = res.read()
    except TimeoutError:
        raise Failure("Kotoba took too long to answer. Check whether the change was made before trying again.") from None
    except (OSError, http.client.HTTPException):
        raise Failure(NOT_RUNNING, 3) from None
    finally:
        conn.close()
    try:
        data = json.loads(raw) if raw else None
    except ValueError:
        data = None
    if res.status >= 400:
        refused = isinstance(data, dict) and "write" in data
        raise Failure(_detail(data, res.status), 4 if refused else 3 if res.status in (502, 503) else 1)
    if raw and data is None:
        raise Failure("that isn't Kotoba answering", 3)
    return data


# -- finding things by name ----------------------------------------------


def fold(text: str) -> str:
    """For comparing names: no matter the case, or how an é is stored."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", text).casefold())


def pick(ref: str, things: list[dict], label: str, what: str, whole: bool = False) -> dict:
    """The one thing `ref` means: its id (or the start of it), its whole name,
    or a part of only one name (not with `whole`). Never guesses between
    several."""
    wanted = fold(ref.strip())
    if not wanted:
        raise Failure(f"the {what} can't be empty", 2)
    for matches in (
        [t for t in things if t["id"] == ref],
        [t for t in things if fold(t[label]) == wanted],
        [t for t in things if len(ref) >= 6 and t["id"].startswith(ref)],
        [] if whole else [t for t in things if wanted in fold(t[label])],
    ):
        if len(matches) == 1:
            return matches[0]
        if matches:
            names = "\n".join(f"  {t['id']}  {plain(t[label])[:80]}" for t in matches[:20])
            more = f"\n  and {len(matches) - 20} more" if len(matches) > 20 else ""
            raise Failure(f"“{ref}” matches {len(matches)} {what}s. Use the id:\n{names}{more}")
    raise Failure(f"no {what} {'is called' if whole else 'matches'} “{ref}”")


def pick_books(refs: list[str]) -> list[dict]:
    books = call("GET", "docs")
    found = [pick(r, books, "title", "book") for r in refs]
    return list({b["id"]: b for b in found}.values())


def pick_library_books(refs: list[str]) -> list[dict]:
    """For a collection: the app doesn't show a book there that was only opened."""
    books = pick_books(refs)
    if opened := [b for b in books if b.get("ephemeral")]:
        names = ", ".join(f"“{plain(b['title'])}”" for b in opened)
        raise Failure(f"not in the library, only opened: {names}. The user can choose Add to library above its text.")
    return books


def pick_collection(ref: str, whole: bool = False) -> dict:
    return pick(ref, call("GET", "collections"), "name", "collection", whole)


def each(books: list[dict], change: Callable[[dict], Any]) -> list[Any]:
    """`change` for every book. When one fails, says how many were done."""
    done = []
    for book in books:
        try:
            done.append(change(book))
        except Failure as err:
            if done:
                err.args = (f"{err}\n  This was at “{book['title']}”: {len(done)} of {len(books)} books were done before it.",)
            raise
    return done


def all_voices() -> list[dict]:
    return [
        {
            "voice": f"{e['id']}/{v['id']}",
            "name": v.get("name") or v["id"],
            "language": v.get("language"),
            "engine_id": e["id"],
            "id": v["id"],
        }
        for e in call("GET", "engines")
        for v in e.get("voices") or []
    ]


def base_language(tag: str) -> str:
    """"en-GB" -> "en"; the two kinds of Norwegian are one, as in the app."""
    base = tag.lower().split("-")[0]
    return "no" if base in ("nb", "nn") else base


def pick_voice(ref: str) -> dict:
    voices = all_voices()
    matches = [v for v in voices if ref in (v["voice"], v["id"])] or [
        v for v in voices if v["name"].casefold() == ref.casefold()
    ]
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise Failure(f"“{ref}” matches several voices: {', '.join(v['voice'] for v in matches)}")
    if not voices:
        raise Failure("Kotoba has no voices ready yet. Try again when its voice model has started.")
    raise Failure(f"no voice “{ref}”; `kotoba voices list` shows them")


# -- output ----------------------------------------------------------------

BOOK_FIELDS = (
    "id", "title", "author", "series", "series_index", "language", "format", "status", "finished",
    "learning", "reading_progress", "speed", "engine_id", "voice_id", "bookmark_count", "created_at",
)  # fmt: skip


def print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def plain(value: Any) -> str:
    """One line for a terminal: a book's title comes from its file, so control
    characters in it must not reach the terminal."""
    if value is None or value == "":
        return "-"
    if isinstance(value, bool):
        return "on" if value else "off"
    text = json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else str(value)
    return "".join(c if c.isprintable() else " " for c in text)


def width(text: str) -> int:
    """Columns in a terminal: Chinese and Japanese characters take two."""
    return sum(0 if unicodedata.combining(c) else 2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def table(rows: list[list[Any]], head: list[str]) -> None:
    cells = [head, *([plain(c) for c in r] for r in rows)]
    widths = [min(60, max(width(r[i]) for r in cells)) for i in range(len(head))]
    for r in cells:
        print("  ".join(c + " " * (w - width(c)) for c, w in zip(r, widths, strict=True)).rstrip())


def book_view(book: dict, names: dict[str, str]) -> dict:
    view = {k: book.get(k) for k in BOOK_FIELDS}
    view["collections"] = [names[c] for c in book.get("collection_ids", []) if c in names]
    view["in_library"] = not book.get("ephemeral")
    return view


def collection_names() -> dict[str, str]:
    return {c["id"]: c["name"] for c in call("GET", "collections")}


def changes(before: dict, after: dict) -> dict[str, list]:
    return {k: [before.get(k), v] for k, v in after.items() if before.get(k) != v}


def report(args: argparse.Namespace, name: str, diff: dict[str, list]) -> None:
    """What a change replaced, so it can be put back."""
    print(f"{plain(name)}: " + (", ".join(f"{k} {plain(a)} -> {plain(b)}" for k, (a, b) in diff.items()) or "nothing to change"))


# -- status ------------------------------------------------------------------

def status(args: argparse.Namespace) -> None:
    # agent.json is the desktop app's; an api reached directly allows it all.
    direct = os.environ.get("KOTOBA_URL") and call("GET", "health")
    access = {"write": True} if direct else call("GET", "agent", "access")
    if args.json:
        print_json({"running": True, **access})
    elif access["write"]:
        print("Kotoba is open. This command may look things up and change them.")
    else:
        print(f'Kotoba is open. This command may look things up. To let it change them, put {{"write": true}} in {access["file"]}.')


# -- books -------------------------------------------------------------------


def books_list(args: argparse.Namespace) -> None:
    names = collection_names()
    books = [book_view(b, names) for b in call("GET", "docs") if not b.get("ephemeral")]
    if args.query:
        q = fold(args.query)
        books = [b for b in books if any(q in fold(b[k] or "") for k in ("title", "author", "series"))]
    if args.collection:
        wanted = pick_collection(args.collection)["name"]
        books = [b for b in books if wanted in b["collections"]]
    if args.no_collection:
        books = [b for b in books if not b["collections"]]
    if args.language:
        lang = args.language.lower()
        books = [b for b in books if (b["language"] or "").lower().split("-")[0] == lang.split("-")[0]]
    if args.finished is not None:
        books = [b for b in books if b["finished"] == args.finished]
    if args.json:
        return print_json(books)
    table(
        [[b["id"], b["title"], b["author"], b["series"], b["language"], ", ".join(b["collections"])] for b in books],
        ["ID", "TITLE", "AUTHOR", "SERIES", "LANGUAGE", "COLLECTIONS"],
    )


def books_show(args: argparse.Namespace) -> None:
    names = collection_names()
    views = [book_view(b, names) for b in pick_books(args.book)]
    if args.json:
        return print_json(views)
    for view in views:
        for k, v in view.items():
            print(f"{k}: {plain(v)}")
        print()


DETAILS = ("title", "author", "series", "series_index", "language")


def books_edit(args: argparse.Namespace) -> None:
    details = {k: getattr(args, k) for k in DETAILS if getattr(args, k) is not None}
    if details.get("series_index") == "":
        details["series_index"] = None
    settings = {k: getattr(args, k) for k in ("speed", "finished", "learning") if getattr(args, k) is not None}
    if not details and not settings and not args.voice:
        raise Failure("nothing to change; `kotoba books edit --help` lists what can be", 2)
    books = pick_books(args.book)
    if "title" in details and len(books) > 1:
        raise Failure("--title is for one book at a time", 2)
    if args.voice:
        voice = pick_voice(args.voice)
        settings |= {"engine_id": voice["engine_id"], "voice_id": voice["id"]}
    out = []

    def edit(book: dict) -> None:
        after = book
        try:
            if details:
                after = call("PATCH", "docs", book["id"], "details", body=details)
            if settings:
                after = call("PATCH", "docs", book["id"], "settings", body=settings)
        finally:  # what was changed before a refusal is told too
            diff = changes({k: book.get(k) for k in BOOK_FIELDS}, {k: after.get(k) for k in BOOK_FIELDS})
            if after is not book:
                out.append({"id": book["id"], "title": after["title"], "changed": diff})
                if not args.json:
                    report(args, after["title"], diff)

    try:
        each(books, edit)
    finally:
        if args.json:
            print_json(out)
        for book in books if args.voice else []:
            spoken, written = voice["language"] or "en-US", details.get("language") or book.get("language")
            if written and base_language(spoken) != base_language(written):
                print(f"kotoba: note: {voice['voice']} speaks {spoken}, but “{plain(book['title'])}” is in {plain(written)}", file=sys.stderr)


# -- collections ---------------------------------------------------------------


def collections_list(args: argparse.Namespace) -> None:
    cols = call("GET", "collections")
    if args.json:
        return print_json([{k: c[k] for k in ("id", "name", "book_count", "document_ids")} for c in cols])
    table([[c["id"], c["name"], c["book_count"]] for c in cols], ["ID", "NAME", "BOOKS"])


def collections_show(args: argparse.Namespace) -> None:
    col = pick_collection(args.collection)
    titles = {b["id"]: b["title"] for b in call("GET", "docs")}
    books = [{"id": i, "title": titles.get(i)} for i in col["document_ids"]]
    if args.json:
        return print_json({"id": col["id"], "name": col["name"], "books": books})
    table([[b["id"], b["title"]] for b in books], ["ID", "TITLE"])


def _put_in(col: dict, books: list[dict]) -> dict:
    done = each(books, lambda b: call("PUT", "collections", col["id"], "items", b["id"]))
    return done[-1] if done else col


def _said(args: argparse.Namespace, col: dict, text: str) -> None:
    if args.json:
        print_json({k: col[k] for k in ("id", "name", "book_count", "document_ids")})
    else:
        print(text)


def collections_create(args: argparse.Namespace) -> None:
    name = " ".join(args.name.split())
    books = pick_library_books(args.book) if args.book else []  # before making it: a wrong title makes nothing
    col = _put_in(call("POST", "collections", body={"name": name}), books)
    _said(args, col, f"Made “{plain(col['name'])}” with {col['book_count']} book(s).")


def collections_rename(args: argparse.Namespace) -> None:
    old = pick_collection(args.collection)
    col = call("PATCH", "collections", old["id"], body={"name": args.name})
    _said(args, col, f"“{plain(old['name'])}” is now “{plain(col['name'])}”.")


def collections_add(args: argparse.Namespace) -> None:
    col = pick_collection(args.collection)
    books = [b for b in pick_library_books(args.book) if b["id"] not in col["document_ids"]]
    col = _put_in(col, books)
    _said(args, col, f"Added {len(books)} book(s) to “{plain(col['name'])}”, {col['book_count']} in it now.")


def collections_remove(args: argparse.Namespace) -> None:
    col = pick_collection(args.collection)
    books = [b for b in pick_books(args.book) if b["id"] in col["document_ids"]]
    done = each(books, lambda b: call("DELETE", "collections", col["id"], "items", b["id"]))
    col = done[-1] if done else col
    _said(args, col, f"Took {len(books)} book(s) out of “{plain(col['name'])}”, {col['book_count']} in it now.")


def collections_delete(args: argparse.Namespace) -> None:
    col = pick_collection(args.collection, whole=True)  # a part of a name could be another one
    if col["book_count"] and not args.yes:
        raise Failure(
            f"“{col['name']}” has {col['book_count']} book(s) in it. The books stay in Kotoba, but which ones were "
            "in it can't be brought back. Ask the user, then add --yes."
        )
    call("DELETE", "collections", col["id"])
    _said(args, col, f"Deleted the collection “{plain(col['name'])}”. Its books are still in the library.")


def collections_order(args: argparse.Namespace) -> None:
    cols = call("GET", "collections")
    ids = [pick(r, cols, "name", "collection")["id"] for r in args.collection]
    cols = call("PUT", "collections", "order", body={"ids": ids})
    if args.json:
        return print_json([{"id": c["id"], "name": c["name"]} for c in cols])
    print("Order: " + ", ".join(plain(c["name"]) for c in cols))


# -- queue ---------------------------------------------------------------------


def _queue(args: argparse.Namespace, state: dict) -> None:
    items = [{"id": i["doc_id"], "title": i["title"], "state": i["state"], "fraction": i["fraction"]} for i in state["items"]]
    paused = bool(state["downloads_paused"])
    # Not paused by the user, and still nothing is being prepared, or only the
    # book that is listened to (on the CPU, while the graphics card is full).
    waiting = None
    if state.get("disk_full"):
        waiting = state["disk_full"]["message"]
    elif state.get("paused"):
        waiting = "Too little video memory is free. It goes on by itself when other programs use less."
    if args.json:
        return print_json({"paused": paused, "waiting": waiting, "items": items})
    if paused:
        print("The queue is paused.")
    if waiting and items:
        some = any(i["state"] == "generating" for i in items)
        what = "Only the book that is listened to" if some else "Nothing"
        print(f"{what} is being prepared now. {plain(waiting)}")
    table([[i["id"], i["title"], i["state"], f"{round((i['fraction'] or 0) * 100)}%"] for i in items], ["ID", "TITLE", "STATE", "READY"])


def queue_list(args: argparse.Namespace) -> None:
    _queue(args, call("GET", "generation"))


def queue_add(args: argparse.Namespace) -> None:
    ids = [b["id"] for b in pick_books(args.book)]
    state = call("POST", "generation", "queue", "batch", body={"doc_ids": ids, "position": 0 if args.first else None})
    _queue(args, state)
    missing = set(ids) - {i["doc_id"] for i in state["items"]}
    if missing:
        raise Failure(f"not queued (still being read in, or already prepared): {', '.join(sorted(missing))}")


def queue_remove(args: argparse.Namespace) -> None:
    states = each(pick_books(args.book), lambda b: call("DELETE", "generation", "queue", b["id"]))
    _queue(args, states[-1])


def queue_pause(args: argparse.Namespace) -> None:
    _queue(args, call("PUT", "generation", "paused", body={"paused": args.action == "pause"}))


# -- voices ----------------------------------------------------------------------


def voices_list(args: argparse.Namespace) -> None:
    voices = [{k: v[k] for k in ("voice", "name", "language")} for v in all_voices()]
    if args.language:
        voices = [v for v in voices if base_language(v["language"] or "en-US") == base_language(args.language)]
    if args.json:
        return print_json(voices)
    table([list(v.values()) for v in voices], ["VOICE", "NAME", "LANGUAGE"])


# -- settings ----------------------------------------------------------------------

# Name -> (the api's name, what a value looks like, what it does). Only these
# can be set; src/agent/server.js has the same list and is what enforces it.
SETTINGS: dict[str, tuple[str, str, str]] = {
    "voice": ("default_voice_id", "voice", "voice for new books, as in `kotoba voices list`"),
    "speed": ("default_speed", "number", "0.5-3.5, for new books"),
    "skip-captions": ("default_skip_captions", "on/off", "leave out picture captions, for new books"),
    "skip-footnotes": ("default_skip_footnotes", "on/off", "leave out footnotes, for new books"),
    "skip-tables": ("default_skip_tables", "on/off", "leave out tables, for new books"),
    "skip-front-matter": ("default_skip_front_matter", "on/off", "leave out copyright pages and the like, for new books"),
    "skip-references": ("default_skip_references", "on/off", "leave out reference lists, for new books"),
    "skip-credits": ("skip_credits", "on/off", "leave out photo credits, in every book"),
    "start-at-body": ("start_at_body", "on/off", "start books at their first chapter"),
    "auto-rewind": ("auto_rewind", "on/off", "go back a few seconds after a pause"),
    "skip-back": ("skip_back_s", "number", "seconds: 10, 15, 30, 45 or 60"),
    "skip-forward": ("skip_forward_s", "number", "seconds: 10, 15, 30, 45 or 60"),
    "add-opened-files": ("add_opened_files", "on/off", "files opened from the file manager join the library"),
    "keep-earlier-voices": ("keep_earlier_voices", "on/off", "parts already heard keep their voice after a change"),
    "audio-quality": ("opus_bitrate_kbps", "number", "kbps for new audio: 16, 24, 32 or 48"),
    "engines-per-book": ("parallel_prepare", "number or auto", "most engines preparing one book, 1-24"),
    "free-video-memory": ("vram_reserve_mb", "number", "MB of video memory to leave for other programs"),
    "languages-read": ("languages_read", "list", "languages the user reads, like en,nl"),
    "preferred-voices": ("preferred_voices", "json", 'voice per language: {"kokoro": {"es": "ef_dora"}}; replaces all'),
}


def parse_value(name: str, kind: str, text: str) -> Any:
    if kind == "on/off":
        return on_off(text)
    if kind == "list":
        return [p.strip() for p in text.split(",") if p.strip()]
    if kind == "json":
        try:
            value = json.loads(text, parse_constant=lambda _: None)
            if not isinstance(value, dict):
                raise ValueError
            return value
        except (ValueError, RecursionError):
            raise Failure(f"{name} has to be a JSON object", 2) from None
    if kind == "number or auto" and text.lower() == "auto":
        return None
    try:
        return int(text) if text.strip().lstrip("-").isdecimal() else number(text)
    except argparse.ArgumentTypeError:
        raise Failure(f"{name} has to be a {kind}, not “{text}”", 2) from None


def shown(name: str, settings: dict) -> Any:
    if name == "voice":
        return f"{settings['default_engine_id']}/{settings['default_voice_id']}"
    value = settings.get(SETTINGS[name][0])
    return "auto" if value is None and SETTINGS[name][1] == "number or auto" else value


def known_setting(name: str) -> str:
    for key, (field, _, _) in SETTINGS.items():
        if name in (key, field):
            return key
    raise Failure(f"no setting “{name}” to change here; `kotoba config list` shows them", 2)


def config_list(args: argparse.Namespace) -> None:
    settings = call("GET", "settings")
    if args.json:
        return print_json({n: {"value": shown(n, settings), "type": k, "about": a} for n, (_, k, a) in SETTINGS.items()})
    table([[n, shown(n, settings), a] for n, (_, _, a) in SETTINGS.items()], ["SETTING", "VALUE", "ABOUT"])


def config_get(args: argparse.Namespace) -> None:
    value = shown(known_setting(args.name), call("GET", "settings"))
    print_json(value) if args.json else print(plain(value))


def config_set(args: argparse.Namespace) -> None:
    name = known_setting(args.name)
    field, kind, _ = SETTINGS[name]
    if kind == "voice":
        voice = pick_voice(args.value)
        body: dict[str, Any] = {"default_engine_id": voice["engine_id"], "default_voice_id": voice["id"]}
    else:
        body = {field: parse_value(name, kind, args.value)}
    before = shown(name, call("GET", "settings"))
    after = shown(name, call("PUT", "settings", body=body))
    diff = changes({name: before}, {name: after})
    print_json(diff) if args.json else report(args, "settings", diff)


# -- the command line ------------------------------------------------------------------


def on_off(text: str) -> bool:
    value = {"on": True, "yes": True, "true": True, "off": False, "no": False, "false": False}.get(text.lower())
    if value is None:
        raise argparse.ArgumentTypeError(f"on or off, not “{text}”")
    return value


def number(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        value = math.nan
    if not math.isfinite(value):
        raise argparse.ArgumentTypeError(f"a number, not “{text}”")
    return value


def series_index(text: str) -> float | str:
    return number(text) if text.strip() else ""


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="kotoba",
        description="Look things up in the running Kotoba app and change them. "
        "A BOOK or COLLECTION is its id, its whole name, or a part only it has.",
    )
    groups = p.add_subparsers(dest="group", required=True, metavar="GROUP")

    def group(name: str, alias: str, text: str) -> Any:
        g = groups.add_parser(name, aliases=[alias] if alias else [], help=text, description=text)
        return g.add_subparsers(dest="action", required=True, metavar="ACTION")

    def action(g: Any, name: str, fn: Any, text: str) -> argparse.ArgumentParser:
        a = g.add_parser(name, help=text, description=text)
        a.add_argument("--json", action="store_true", help="answer as JSON")
        a.set_defaults(fn=fn)
        return a

    a = groups.add_parser("status", help="Whether Kotoba is open, and what this command may do")
    a.add_argument("--json", action="store_true", help="answer as JSON")
    a.set_defaults(fn=status)

    g = group("books", "book", "The books in the library")
    a = action(g, "list", books_list, "List books")
    a.add_argument("query", nargs="?", help="part of a title, author or series")
    a.add_argument("--collection", metavar="COLLECTION")
    a.add_argument("--no-collection", action="store_true", help="only books in no collection")
    a.add_argument("--language", metavar="CODE", help="like ja")
    a.add_argument("--finished", type=on_off, metavar="on|off")
    a = action(g, "show", books_show, "Show books in full")
    a.add_argument("book", nargs="+", metavar="BOOK")
    a = action(g, "edit", books_edit, "Change books; an empty value ('') clears it, except for a title")
    a.add_argument("book", nargs="+", metavar="BOOK")
    a.add_argument("--title")
    a.add_argument("--author")
    a.add_argument("--series")
    a.add_argument("--series-index", type=series_index, metavar="NUMBER")
    a.add_argument("--language", metavar="CODE", help="changes how it is read aloud: prepared audio is made again")
    a.add_argument("--voice", metavar="VOICE", help="prepared audio is made again")
    a.add_argument("--speed", type=number, metavar="NUMBER")
    a.add_argument("--finished", type=on_off, metavar="on|off")
    a.add_argument("--learning", type=on_off, metavar="on|off", help="a book to learn its language with")

    g = group("collections", "collection", "Collections of books")
    action(g, "list", collections_list, "List collections")
    a = action(g, "show", collections_show, "List the books in a collection")
    a.add_argument("collection", metavar="COLLECTION")
    a = action(g, "create", collections_create, "Make a collection, with books in it if given")
    a.add_argument("name", metavar="NAME")
    a.add_argument("book", nargs="*", metavar="BOOK")
    a = action(g, "rename", collections_rename, "Rename a collection")
    a.add_argument("collection", metavar="COLLECTION")
    a.add_argument("name", metavar="NEW-NAME")
    for name, fn, text in (
        ("add", collections_add, "Put books in a collection"),
        ("remove", collections_remove, "Take books out of a collection (they stay in the library)"),
    ):
        a = action(g, name, fn, text)
        a.add_argument("collection", metavar="COLLECTION")
        a.add_argument("book", nargs="+", metavar="BOOK")
    a = action(g, "delete", collections_delete, "Delete a collection (its books stay in the library)")
    a.add_argument("collection", metavar="COLLECTION", help="its id or whole name")
    a.add_argument("--yes", action="store_true", help="also when there are books in it")
    a = action(g, "order", collections_order, "Put collections in this order; the others follow")
    a.add_argument("collection", nargs="+", metavar="COLLECTION")

    g = group("queue", "", "Books being prepared for listening")
    action(g, "list", queue_list, "Show the queue")
    a = action(g, "add", queue_add, "Prepare books")
    a.add_argument("book", nargs="+", metavar="BOOK")
    a.add_argument("--first", action="store_true", help="before the others")
    a = action(g, "remove", queue_remove, "Stop preparing books; what is ready stays")
    a.add_argument("book", nargs="+", metavar="BOOK")
    action(g, "pause", queue_pause, "Pause the queue")
    action(g, "resume", queue_pause, "Go on with the queue")

    g = group("voices", "voice", "The voices there are")
    a = action(g, "list", voices_list, "List voices")
    a.add_argument("--language", metavar="CODE")

    g = group("config", "", "Kotoba's settings")
    action(g, "list", config_list, "List the settings, their values and what they do")
    a = action(g, "get", config_get, "Show one setting")
    a.add_argument("name", metavar="SETTING")
    a = action(g, "set", config_set, "Change one setting")
    a.add_argument("name", metavar="SETTING")
    a.add_argument("value", metavar="VALUE")
    return p


def main(argv: list[str]) -> int:
    # Titles are in any language, whatever the terminal's locale says.
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="backslashreplace")  # pyright: ignore[reportAttributeAccessIssue] -- a TextIOWrapper here
    args = parser().parse_args(argv)
    try:
        args.fn(args)
        sys.stdout.flush()
    except Failure as err:
        sys.stdout.flush()  # what was done before it comes first
        print("kotoba: " + "\n".join(plain(line) for line in str(err).split("\n")), file=sys.stderr)
        return err.code
    except argparse.ArgumentTypeError as err:
        print(f"kotoba: {err}", file=sys.stderr)
        return 2
    except BrokenPipeError:  # `kotoba books list | head`
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
    except OSError as err:  # the output went to a full disk, say
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        print(f"kotoba: couldn't write the answer: {err.strerror}", file=sys.stderr)
        return 1
    except UnicodeEncodeError:
        print("kotoba: that isn't valid text", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("kotoba: stopped; what was already changed stays changed", file=sys.stderr)
        return 130
    return 0


def run() -> NoReturn:
    sys.exit(main(sys.argv[1:]))


if __name__ == "__main__":
    run()
