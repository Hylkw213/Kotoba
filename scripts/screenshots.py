"""The browser half of scripts/screenshots.sh, which runs it.

    screenshots.py books CACHE OUT     packs the Standard Ebooks sources in
                                       CACHE as EPUBs, their covers as PNG
    screenshots.py shoot IMAGES FRAMES fills the library of the api on
                                       127.0.0.1:8000, then writes
                                       {reader,listen,library,languages}-{light,dark}.png
                                       to IMAGES and the frames of the demo,
                                       with an ffmpeg concat list, to FRAMES
"""

import json
import os
import re
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

from playwright.sync_api import Browser, Page, sync_playwright
from playwright.sync_api import TimeoutError as PlaywrightTimeout

BASE = "http://127.0.0.1:8000/"
SIZE = {"width": 1440, "height": 900}
ALICE = "Alice’s Adventures in Wonderland"
# How far each book has been read, so that the library looks like one in use.
READ = {"The Time Machine": 0.62, "Pride and Prejudice": 0.34, "Dracula": 0.18}
COLLECTIONS = {"Gothic": ["Dracula", "Frankenstein", "Jekyll"], "Short reads": ["Time Machine", "Christmas Carol", "Alice"]}


def launch(p) -> Browser:
    return p.chromium.launch(
        executable_path=os.environ.get("KOTOBA_SHOTS_CHROMIUM"),
        args=["--autoplay-policy=no-user-gesture-required"],
    )


# ---- books


def pack_books(cache: Path, out: Path) -> None:
    with sync_playwright() as p:
        browser = launch(p)
        page = browser.new_page(viewport={"width": 700, "height": 1050})
        for src in sorted(cache.glob("*/src")):
            # Kotoba reads raster covers only; theirs are SVG.
            page.goto((src / "epub/images/cover.svg").as_uri())
            cover = page.screenshot()
            with zipfile.ZipFile(out / f"{src.parent.name}.epub", "w", zipfile.ZIP_DEFLATED) as z:
                z.write(src / "mimetype", "mimetype", zipfile.ZIP_STORED)
                for f in sorted(src.rglob("*")):
                    name = f.relative_to(src).as_posix()
                    if f.is_dir() or name in ("mimetype", "epub/images/cover.svg"):
                        continue
                    if name == "epub/content.opf":
                        opf = f.read_text(encoding="utf-8")
                        opf = re.sub(r'<item [^>]*href="images/cover\.svg"[^>]*/>',
                                     '<item href="images/cover.png" id="cover.png" media-type="image/png" properties="cover-image"/>', opf)
                        z.writestr(name, opf)
                    else:
                        z.write(f, name)
                z.writestr("epub/images/cover.png", cover)
        browser.close()


# ---- the library


def api(method: str, path: str, body: object = None):
    req = urllib.request.Request(BASE + "api/" + path, method=method, headers={"Content-Type": "application/json"},
                                 data=None if body is None else json.dumps(body).encode())
    with urllib.request.urlopen(req, timeout=120) as res:
        data = res.read()
    return json.loads(data) if data else None


def wait_for(what: str, ready, seconds: int):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if found := ready():
            return found
        time.sleep(1)
    sys.exit(f"gave up waiting for {what}")


def fill_library(expected: int) -> dict[str, dict]:
    api("POST", "library/sync")

    def all_ready():
        docs = api("GET", "docs")
        return docs if len(docs) >= expected and all(d["status"] == "ready" for d in docs) else None

    docs = {d["title"]: d for d in wait_for("the books to be read in", all_ready, 600)}

    def find(part: str) -> dict:
        return next(d for t, d in docs.items() if part in t)

    for name, books in COLLECTIONS.items():
        made = api("POST", "collections", {"name": name})
        for book in books:
            api("PUT", f"collections/{made['id']}/items/{find(book)['id']}")

    quijote = next(d for d in docs.values() if d["filename"].endswith("quijote-es.epub"))
    quixote = next(d for d in docs.values() if d["filename"].endswith("quixote-en.epub"))
    api("PUT", f"docs/{quijote['id']}/reference", {"reference_document_id": quixote["id"]})
    api("PATCH", f"docs/{quijote['id']}/settings", {"learning": True})
    return docs


def sentences(doc_id: str) -> list[str]:
    text = api("GET", f"docs/{doc_id}/text")
    return [s["id"] for b in text["blocks"] for s in b.get("sentences", [])]


def sentence_with(doc_id: str, words: str) -> str:
    """The sentence that begins with these words."""
    for b in api("GET", f"docs/{doc_id}/text")["blocks"]:
        at = b["text"].find(words)
        if at >= 0:
            return next(s["id"] for s in b["sentences"] if s["char_start"] <= b["char_start"] + at < s["char_end"])
    sys.exit(f"no sentence with {words!r}")


def put_place(doc_id: str, sentence_id: str) -> None:
    api("PUT", f"docs/{doc_id}/position", {"position_sentence_id": sentence_id})


def set_reading_places(docs: dict[str, dict]) -> None:
    """How far each book is, the last one read most recently: Alice, at
    its first chapter."""
    for title, part in READ.items():
        ids = sentences(docs[title]["id"])
        put_place(docs[title]["id"], ids[int(len(ids) * part)])
    put_place(docs[ALICE]["id"], sentence_with(docs[ALICE]["id"], "Alice was beginning to get"))


# ---- the pictures


def open_page(browser: Browser, scheme: str) -> Page:
    page = browser.new_page(viewport=SIZE, color_scheme=scheme)
    page.set_default_timeout(15_000)
    page.goto(BASE)
    page.locator('[data-action="library"]').wait_for()
    return page


def settle(page: Page, ms: int = 1500) -> None:
    page.mouse.move(SIZE["width"] - 2, 2)  # nothing shows as pointed at
    page.wait_for_timeout(ms)


def go(page: Page, action: str) -> None:
    page.locator(f'.nav-item[data-action="{action}"]').click()
    settle(page)


def read_aloud(page: Page, doc: dict, words: str) -> None:
    """Opens the book, has the voice read from the sentence with these words
    and waits until it is a few words in."""
    sentence = sentence_with(doc["id"], words)
    put_place(doc["id"], sentence)
    page.evaluate("id => { location.hash = `#/doc/${id}`; }", doc["id"])
    first = page.locator(f'[data-sentence-id="{sentence}"]').first
    first.wait_for()
    settle(page, 1000)
    # Its first line: the box around a sentence that starts halfway a line
    # begins with another one.
    x, y = first.evaluate("el => { const r = el.getClientRects()[0]; return [r.x + 6, r.y + r.height / 2]; }")
    page.mouse.click(x, y)
    # The click starts it, unless the book was paused; a voice's first
    # sentences can take a while.
    play = page.get_by_role("button", name="Play", exact=True)
    for _ in range(20):
        try:
            page.locator(".current-word").first.wait_for(timeout=6_000)
            break
        except PlaywrightTimeout:
            if play.is_visible():
                play.click()
    else:
        sys.exit(f"{doc['title']} wasn't read out loud")
    settle(page, 2500)


def pictures(browser: Browser, docs: dict[str, dict], out: str) -> None:
    english_pictures(browser, docs, out)
    language_pictures(browser, docs, out)


def english_pictures(browser: Browser, docs: dict[str, dict], out: str) -> None:
    for scheme in ("light", "dark"):
        set_reading_places(docs)
        page = open_page(browser, scheme)
        read_aloud(page, docs[ALICE], "There was nothing so")
        page.screenshot(path=f"{out}/reader-{scheme}.png")
        page.get_by_role("button", name="Listen", exact=True).or_(page.get_by_role("tab", name="Listen", exact=True)).click()
        settle(page)
        page.screenshot(path=f"{out}/listen-{scheme}.png")
        page.keyboard.press("Space")  # pause
        page.get_by_role("button", name="Close document").click()
        go(page, "library")
        page.screenshot(path=f"{out}/library-{scheme}.png")
        page.close()


def language_pictures(browser: Browser, docs: dict[str, dict], out: str) -> None:
    quijote = next(d for d in docs.values() if d["filename"].endswith("quijote-es.epub"))
    for scheme in ("light", "dark"):
        page = open_page(browser, scheme)
        read_aloud(page, quijote, "Una olla de algo")
        page.screenshot(path=f"{out}/languages-{scheme}.png")
        page.keyboard.press("Space")
        page.close()


def demo(browser: Browser, docs: dict[str, dict], frames: Path) -> None:
    """From the library into a book, and the first sentences read out loud
    (by now their audio is there)."""
    set_reading_places(docs)
    page = open_page(browser, "light")
    go(page, "library")
    shots: list[tuple[float, str]] = []

    def film(seconds: float) -> None:
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            name = f"{len(shots):04}.png"
            shots.append((time.monotonic(), name))
            page.screenshot(path=frames / name)
            page.wait_for_timeout(30)

    film(1.5)
    page.get_by_role("button", name=ALICE).or_(page.get_by_text(ALICE)).first.click()
    film(1.5)
    page.get_by_role("button", name="Play", exact=True).click()
    page.mouse.move(SIZE["width"] - 2, 2)
    film(11)
    page.keyboard.press("Space")
    page.close()
    ends = [at for at, _ in shots[1:]] + [shots[-1][0] + 0.1]
    (frames / "list.txt").write_text("".join(f"file '{name}'\nduration {end - at:.3f}\n" for (at, name), end in zip(shots, ends, strict=True)))


if __name__ == "__main__":
    mode, first, second = sys.argv[1:]
    if mode == "books":
        pack_books(Path(first), Path(second))
    else:
        books = fill_library(expected=12)
        with sync_playwright() as p:
            chromium = launch(p)
            pictures(chromium, books, first)
            demo(chromium, books, Path(second))
            chromium.close()
        print("pictures written to", first)
