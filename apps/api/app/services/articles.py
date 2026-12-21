"""Web articles (#140): fetches a page, takes the article out of it and
writes it as a small EPUB, which is then imported like any other book.

Only a short list of tags survives into the EPUB, without attributes, so no
script, style or link of the page does. Pictures are fetched, checked and
stored in the file.
"""

from __future__ import annotations

import asyncio
import datetime
import io
import json
import re
import uuid
import warnings
import zipfile
from dataclasses import dataclass, field
from html import escape, unescape
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx
import lxml.html
from lxml import etree  # pyright: ignore[reportAttributeAccessIssue] -- lxml has no type information
from PIL import Image
from textpipe.generated_book import CODE_CLASS

from app.services import web_fetch
from app.services.web_fetch import FetchError, Fetched

MAX_IMAGES = 30
MAX_IMAGES_BYTES = 40 * 1024 * 1024
IMAGE_CONCURRENCY = 8
IMAGES_TIMEOUT_S = 20.0  # for all of them; what isn't there by then is left out
# Less text than this isn't an article but a login page, a teaser or an
# empty shell that JavaScript would have filled.
MIN_WORDS = 60
# A page that says it isn't free is a teaser below this.
MIN_PAYWALLED_WORDS = 400

_IMAGE_TYPES = {"JPEG": ("jpg", "image/jpeg"), "PNG": ("png", "image/png"), "GIF": ("gif", "image/gif"), "WEBP": ("webp", "image/webp")}

_BLOCKS = {"p", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "blockquote", "pre", "table", "thead", "tbody", "tr", "td", "th", "figure", "figcaption", "hr", "br", "div"}
_INLINE = {"em": "em", "i": "em", "strong": "strong", "b": "strong", "sub": "sub", "sup": "sup", "code": "code"}
_DROPPED = {"script", "style", "noscript", "iframe", "object", "embed", "form", "svg", "math", "template", "head", "title", "button", "input", "select", "textarea", "video", "audio"}

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufffe\uffff]")


class ArticleError(Exception):
    """No article could be made; the message is meant for the user."""


@dataclass
class Article:
    url: str
    title: str
    body: etree._Element  # <body> with clean tags; <img src> is absolute
    words: int
    author: str | None = None
    site: str | None = None
    date: str | None = None  # YYYY-MM-DD
    language: str | None = None
    cover_url: str | None = None
    images: dict[str, tuple[str, str, bytes]] = field(default_factory=dict)  # url -> (name, type, data)


def _clean_text(text: str | None) -> str:
    return _CONTROL.sub("", text or "")


def _append_text(parent: etree._Element, text: str) -> None:
    if not text:
        return
    if len(parent):
        parent[-1].tail = (parent[-1].tail or "") + text
    else:
        parent.text = (parent.text or "") + text


def _copy_clean(src: etree._Element, dst: etree._Element, base_url: str) -> None:
    """Copies `src`'s content into `dst`, keeping only known tags. Iterative,
    since a page decides how deeply it is nested."""
    # (source node, target) still to enter, or (None, target, tail) to append.
    stack: list[tuple] = [("children", src, dst)]
    while stack:
        op, node, target = stack.pop()
        if op == "tail":
            _append_text(target, _clean_text(node))
            continue
        if op == "children":
            _append_text(target, _clean_text(node.text))
            for child in reversed(node):
                stack.append(("tail", child.tail, target))
                stack.append(("node", child, target))
            continue
        tag = node.tag.lower() if isinstance(node.tag, str) else None
        if tag is None or tag in _DROPPED:
            continue
        if tag == "h1":
            tag = "h2"  # the article's title is the only h1
        if tag in ("img", "graphic"):
            source = (node.get("src") or "").strip()
            try:
                url = urljoin(base_url, source) if source else ""
                ok = urlsplit(url).scheme in ("http", "https")
            except ValueError:
                ok = False
            if ok:
                etree.SubElement(target, "img", src=url, alt=_clean_text(node.get("alt")))
            continue
        if tag == "pre":
            # Code: shown, but not read aloud (textpipe's CODE_CLASS).
            # <pre><code> comes out of trafilatura as two <pre>s, indented.
            node = next(node.iterdescendants("pre"), node)
            code = etree.SubElement(target, "pre", {"class": CODE_CLASS})
            code.text = _clean_text("".join(t for t in node.itertext() if isinstance(t, str))).strip("\n")
            continue
        if tag in _BLOCKS or tag in _INLINE:
            target = etree.SubElement(target, _INLINE.get(tag, tag))
        stack.append(("children", node, target))


def _count_words(body: etree._Element) -> int:
    return len(" ".join(body.itertext()).split())


def _json_ld_paywalled(html: lxml.html.HtmlElement) -> bool:
    """Whether the page's own metadata says the article isn't free."""
    for script in html.iterfind(".//script[@type='application/ld+json']"):
        try:
            todo = [json.loads(script.text or "")]
        except (ValueError, RecursionError):
            continue
        while todo:
            item = todo.pop()
            if isinstance(item, list):
                todo += item
            elif isinstance(item, dict):
                if str(item.get("isAccessibleForFree", "")).strip().lower() == "false":
                    return True
                todo += [v for v in item.values() if isinstance(v, (dict, list))]
    return False


def _unwrap_inline_code(tree: lxml.html.HtmlElement) -> None:
    """trafilatura turns every <code> into a block of its own, which cuts the
    sentence it is in into pieces. Keep only the text of the inline ones."""
    for el in list(tree.iter("code", "kbd", "samp", "tt")):
        if el.getparent() is None or next(el.iterancestors("pre"), None) is not None:
            continue
        if "\n" not in el.text_content().strip():
            el.drop_tag()


def _join_split_article(tree: lxml.html.HtmlElement) -> None:
    """Some sites cut an article into several blocks with ads in between
    (Ars Technica). trafilatura keeps the first only, without a word about
    the rest. Put the text of blocks that look the same into the first."""
    for article in tree.iter("article"):
        blocks: dict[tuple[str, str], list[lxml.html.HtmlElement]] = {}
        for el in article.iter("div", "section"):
            if el.get("class") and sum(len(p.text_content().split()) for p in el.iterchildren("p")) >= 50:
                blocks.setdefault((el.tag, el.get("class")), []).append(el)
        for first, *rest in blocks.values():
            for el in rest:
                if first in el.iterancestors() or el in first.iterancestors():
                    continue
                for child in list(el):
                    first.append(child)  # takes its tail text along


_REFRESH = re.compile(rb"""<meta[^>]+http-equiv=["']?refresh["']?[^>]+content=["']?\s*\d+\s*;\s*url=([^"'>]+)""", re.IGNORECASE)


def refresh_target(page: Fetched) -> str | None:
    """Where a page that only redirects ("click here") sends the browser."""
    if len(page.content) > 20_000:
        return None
    found = _REFRESH.search(page.content)
    if found is None:
        return None
    try:
        return web_fetch.clean_url(urljoin(page.url, unescape(found.group(1).decode("utf-8", "replace")).strip()))
    except (ValueError, FetchError):
        return None


def _parse_page(page: Fetched) -> lxml.html.HtmlElement | None:
    from trafilatura.utils import load_html

    return load_html(page.content)


def extract_article(page: Fetched) -> Article:
    """The article in a fetched page. CPU-bound: call it in a thread."""
    # Imported here: they take a while, and most launches never need them.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # urllib3 on SOCKS, which isn't used
        import trafilatura

    tree = _parse_page(page)
    if tree is None:
        raise ArticleError("This page is empty or can't be read.")
    paywalled = _json_ld_paywalled(tree)
    language = (tree.get("lang") or "").strip() or None
    metadata = trafilatura.extract_metadata(tree, default_url=page.url)
    _join_split_article(tree)
    _unwrap_inline_code(tree)
    html = trafilatura.extract(
        tree,
        url=page.url,
        output_format="html",
        include_comments=False,
        include_images=True,
        include_formatting=True,
        include_tables=True,
    )
    title = _clean_text(metadata.title if metadata else None).strip()
    body = etree.Element("body")
    if html:
        found = lxml.html.fromstring(html).find("body")
        if found is not None:
            _copy_clean(found, body, page.url)
    _drop_repeated_title(body, title)
    words = _count_words(body)
    if words < (MIN_PAYWALLED_WORDS if paywalled else MIN_WORDS):
        if paywalled:
            raise ArticleError("This article is behind a paywall: the site only shows the beginning.")
        raise ArticleError(
            "No article found on this page. It may need a login or JavaScript to show its text, or it isn't an article."
        )
    return Article(
        url=page.url,
        title=title or urlsplit(page.url).hostname or "Article",
        body=body,
        words=words,
        author=_clean_text(metadata.author).strip() or None,
        site=_clean_text(metadata.sitename).strip() or urlsplit(page.url).hostname,
        date=metadata.date or None,
        language=language,
        cover_url=urljoin(page.url, metadata.image) if metadata.image else None,
    )


def article_from_html(html: str, *, url: str, title: str, author: str | None, site: str | None, date: str | None) -> Article:
    """An article from a feed item that carries its whole text."""
    body = etree.Element("body")
    parsed = lxml.html.fragment_fromstring(html, create_parent="body")  # pyright: ignore[reportArgumentType] -- lxml takes a tag name too
    _copy_clean(parsed, body, url)
    _drop_repeated_title(body, title)
    return Article(url=url, title=title, body=body, words=_count_words(body), author=author, site=site, date=date)


def set_title(article: Article, title: str) -> None:
    article.title = title
    _drop_repeated_title(article.body, title)


def _drop_repeated_title(body: etree._Element, title: str) -> None:
    """The title is added as the heading; don't read it out twice."""
    first = next((e for e in body.iter() if e is not body and e.text and e.text.strip()), None)
    if first is None or first.tag not in ("h2", "h3"):
        return
    if " ".join("".join(first.itertext()).split()).casefold() == " ".join(title.split()).casefold():
        parent = first.getparent()
        tail = first.tail
        previous = first.getprevious()
        parent.remove(first)
        if tail and tail.strip():
            if previous is not None:
                previous.tail = (previous.tail or "") + tail
            else:
                parent.text = (parent.text or "") + tail


def _check_image(data: bytes) -> tuple[str, str] | None:
    """(extension, media type) of an image worth showing, or None."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as image:
                kind, (width, height) = image.format, image.size
                image.verify()
    except Exception:
        return None
    if width < 50 or height < 50:  # an icon or a tracking pixel
        return None
    return _IMAGE_TYPES.get(kind or "")


async def fetch_images(client: httpx.AsyncClient, article: Article) -> None:
    """Fetches the article's pictures and cover. One that fails is left out."""
    urls = list(dict.fromkeys(img.get("src") for img in article.body.iter("img")))[:MAX_IMAGES]
    if article.cover_url and article.cover_url not in urls:
        urls.append(article.cover_url)
    gate = asyncio.Semaphore(IMAGE_CONCURRENCY)
    total = 0

    async def one(index: int, url: str) -> None:
        nonlocal total
        async with gate:
            if total >= MAX_IMAGES_BYTES:
                return
            try:
                got = await web_fetch.fetch(client, url, max_bytes=web_fetch.MAX_IMAGE_BYTES, accept="image/webp,image/png,image/jpeg,image/gif")
            except FetchError:
                return
            total += len(got.content)
            kind = await asyncio.to_thread(_check_image, got.content)
            if kind is not None:
                article.images[url] = (f"image{index}.{kind[0]}", kind[1], got.content)

    try:
        async with asyncio.timeout(IMAGES_TIMEOUT_S):
            await asyncio.gather(*(one(i, u) for i, u in enumerate(urls)))
    except TimeoutError:
        pass


def write_epub(article: Article, path: Path) -> None:
    """Writes `article` as an EPUB 3 file."""
    body = etree.fromstring(etree.tostring(article.body))
    for img in list(body.iter("img")):
        stored = article.images.get(img.get("src"))
        if stored is not None:
            img.set("src", stored[0])
            continue
        parent, previous = img.getparent(), img.getprevious()
        if img.tail:
            if previous is not None:
                previous.tail = (previous.tail or "") + img.tail
            else:
                parent.text = (parent.text or "") + img.tail
            img.tail = None
        parent.remove(img)
    content = "".join(
        [escape(body.text or "", quote=False), *(etree.tostring(child, encoding="unicode") for child in body)]
    )
    title, lang = escape(article.title), escape(article.language or "")
    modified = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    cover = article.images.get(article.cover_url or "")
    dc = [
        f'<dc:identifier id="id">urn:uuid:{uuid.uuid4()}</dc:identifier>',
        f"<dc:title>{title}</dc:title>",
        f"<dc:language>{lang or 'und'}</dc:language>",
        f"<dc:source>{escape(article.url)}</dc:source>",
    ]
    if article.author or article.site:
        dc.append(f"<dc:creator>{escape(article.author or article.site or '')}</dc:creator>")
    if article.site:
        dc.append(f"<dc:publisher>{escape(article.site)}</dc:publisher>")
    if article.date:
        dc.append(f"<dc:date>{escape(article.date)}</dc:date>")
    items = [
        f'<item id="i{n}" href="{name}" media-type="{kind}"{" properties=" + chr(34) + "cover-image" + chr(34) if cover and name == cover[0] else ""}/>'
        for n, (name, kind, _data) in enumerate(article.images.values())
    ]
    xmlns = 'xmlns="http://www.w3.org/1999/xhtml"'
    files = {
        "META-INF/container.xml": '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/book.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
        "OEBPS/book.opf": f'<?xml version="1.0" encoding="utf-8"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/">{"".join(dc)}<meta property="dcterms:modified">{modified}</meta></metadata><manifest><item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/><item id="article" href="article.xhtml" media-type="application/xhtml+xml"/>{"".join(items)}</manifest><spine><itemref idref="article"/></spine></package>',
        "OEBPS/nav.xhtml": f'<?xml version="1.0" encoding="utf-8"?><html {xmlns} xmlns:epub="http://www.idpf.org/2007/ops"><head><title>{title}</title></head><body><nav epub:type="toc"><ol><li><a href="article.xhtml">{title}</a></li></ol></nav></body></html>',
        "OEBPS/article.xhtml": f'<?xml version="1.0" encoding="utf-8"?><html {xmlns}><head><title>{title}</title></head><body><h1>{title}</h1>{content}</body></html>',
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", zipfile.ZIP_STORED)
        for name, text in files.items():
            zf.writestr(name, text)
        for name, _kind, data in article.images.values():
            zf.writestr(zipfile.ZipInfo(f"OEBPS/{name}"), data, zipfile.ZIP_STORED)


def check_is_page(page: Fetched) -> None:
    kind = page.content_type
    start = page.content[:1000].lstrip().lower()
    if kind == "application/pdf" or start.startswith(b"%pdf-"):
        raise ArticleError("This link is a PDF file. Download it and add it as a file instead.")
    if looks_like_feed(page):
        raise ArticleError("This link is a feed, not an article. Add it on the Feeds page.")
    if kind and kind not in ("text/html", "application/xhtml+xml", "text/plain", "application/octet-stream"):
        raise ArticleError(f"This link isn't a web page ({kind}).")


def looks_like_feed(page: Fetched) -> bool:
    if page.content_type in ("application/rss+xml", "application/atom+xml", "application/rdf+xml"):
        return True
    if page.content_type in ("text/html", "application/xhtml+xml"):
        return False
    return re.search(rb"<(rss|feed|rdf:RDF)[\s>]", page.content[:4000]) is not None


async def _fetch_page(client: httpx.AsyncClient, url: str) -> Fetched:
    return await web_fetch.fetch(
        client, url, max_bytes=web_fetch.MAX_PAGE_BYTES, accept="text/html,application/xhtml+xml;q=0.9,*/*;q=0.5"
    )


async def fetch_article(client: httpx.AsyncClient, url: str) -> Article:
    page = await _fetch_page(client, url)
    if (target := refresh_target(page)) is not None:
        page = await _fetch_page(client, target)
    check_is_page(page)
    return await asyncio.to_thread(extract_article, page)
