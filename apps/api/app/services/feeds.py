"""RSS and Atom feeds (#140): finding, reading and storing them.

A feed is only a list of links. Refreshing one happens when the user asks
for it, and fetches the feed itself, not its articles.
"""

from __future__ import annotations

import asyncio
import calendar
import datetime
import hashlib
import io
from dataclasses import dataclass, field
from urllib.parse import urljoin

import httpx
import lxml.html
from lxml import etree  # pyright: ignore[reportAttributeAccessIssue] -- lxml has no type information

from app.db import Transaction
from app.services import articles, web_fetch
from app.services.web_fetch import FetchError, Fetched

MAX_ITEMS = 200
SUMMARY_CHARS = 300
# Feed text at least this long is taken to be the whole article; anything
# shorter may be a teaser, and then the page itself is fetched.
MIN_FULL_TEXT_WORDS = 300

_ACCEPT = "application/rss+xml,application/atom+xml,application/xml;q=0.9,text/xml;q=0.9,text/html;q=0.8,*/*;q=0.5"


class FeedError(Exception):
    """The message is meant for the user."""


@dataclass
class ParsedItem:
    id: str
    url: str | None
    title: str
    author: str | None
    published_at: str | None
    summary: str
    content_html: str | None


@dataclass
class ParsedFeed:
    url: str
    title: str
    site_url: str | None
    items: list[ParsedItem] = field(default_factory=list)


def plain_text(html: str | None) -> str:
    if not html or not html.strip():
        return ""
    try:
        text = lxml.html.fragment_fromstring(html, create_parent=True).text_content()
    except (etree.LxmlError, ValueError):
        text = html
    return " ".join(text.split())


def _title(entry) -> str:
    title = entry.get("title") or ""
    # In a plain-text title, "<video>" is text and not a tag.
    if entry.get("title_detail", {}).get("type") == "text/plain":
        return " ".join(title.split())
    return plain_text(title)


def _http_url(base: str, raw: str | None) -> str | None:
    if not raw:
        return None
    try:
        return web_fetch.clean_url(urljoin(base, raw))
    except (ValueError, FetchError):
        return None


def parse_feed(page: Fetched) -> ParsedFeed | None:
    """None if `page` isn't a feed. CPU-bound: call it in a thread."""
    import feedparser

    # As a stream: feedparser takes a plain string for a link or a file name.
    parsed = feedparser.parse(
        io.BytesIO(page.content),
        response_headers={"content-type": page.headers.get("content-type", ""), "content-location": page.url},
    )
    if not parsed.version:
        return None
    feed = ParsedFeed(
        url=page.url,
        title=plain_text(parsed.feed.get("title")) or page.url,
        site_url=_http_url(page.url, parsed.feed.get("link")),
    )
    seen: set[str] = set()
    for entry in parsed.entries:
        url = _http_url(page.url, entry.get("link"))
        contents = [c.get("value") or "" for c in entry.get("content", [])]
        content = max([*contents, entry.get("summary") or ""], key=len)
        text = plain_text(content)
        key = entry.get("id") or url or entry.get("title")
        if not key or (url is None and not text):
            continue
        item_id = hashlib.sha256(key.encode()).hexdigest()[:16]
        if item_id in seen:
            continue
        seen.add(item_id)
        when = entry.get("published_parsed") or entry.get("updated_parsed")
        summary = plain_text(entry.get("summary")) or text
        if len(summary) > SUMMARY_CHARS:
            summary = summary[:SUMMARY_CHARS].rsplit(" ", 1)[0] + "…"
        feed.items.append(
            ParsedItem(
                id=item_id,
                url=url,
                title=_title(entry) or summary[:80] or url or "Untitled",
                author=plain_text(entry.get("author")) or None,
                published_at=datetime.datetime.fromtimestamp(calendar.timegm(when), datetime.timezone.utc).isoformat() if when else None,
                summary=summary,
                content_html=content if len(text.split()) >= MIN_FULL_TEXT_WORDS else None,
            )
        )
        if len(feed.items) >= MAX_ITEMS:
            break
    return feed


def find_feed_link(page: Fetched) -> str | None:
    """The feed a web page points to, for someone who pastes the site's link."""
    try:
        tree = lxml.html.fromstring(page.content)
    except (etree.LxmlError, ValueError):
        return None
    for link in tree.iter("link"):
        if "alternate" in (link.get("rel") or "").lower().split() and (link.get("type") or "").lower() in (
            "application/rss+xml",
            "application/atom+xml",
        ):
            if url := _http_url(page.url, link.get("href")):
                return url
    return None


async def load_feed(client: httpx.AsyncClient, url: str) -> ParsedFeed:
    page = await web_fetch.fetch(client, url, max_bytes=web_fetch.MAX_PAGE_BYTES, accept=_ACCEPT)
    if not articles.looks_like_feed(page):
        link = await asyncio.to_thread(find_feed_link, page)
        if link is None:
            raise FeedError("No feed found at this link.")
        page = await web_fetch.fetch(client, link, max_bytes=web_fetch.MAX_PAGE_BYTES, accept=_ACCEPT)
    feed = await asyncio.to_thread(parse_feed, page)
    if feed is None:
        raise FeedError("This feed can't be read.")
    return feed


async def store_items(tx: Transaction, feed_id: str, feed: ParsedFeed, now: str) -> None:
    """Replaces what the feed listed before. `first_seen_at`
    is kept, since it orders the items that have no date."""
    cur = await tx.execute("SELECT id, first_seen_at FROM feed_items WHERE feed_id = ?", (feed_id,))
    seen = {r["id"]: r["first_seen_at"] for r in await cur.fetchall()}
    await tx.execute("DELETE FROM feed_items WHERE feed_id = ?", (feed_id,))
    await tx.executemany(
        "INSERT INTO feed_items (feed_id, id, url, url_key, title, author, published_at, summary, content_html, first_seen_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (feed_id, i.id, i.url, web_fetch.url_key(i.url) if i.url else None, i.title, i.author, i.published_at,
             i.summary, i.content_html, seen.get(i.id, now))
            for i in feed.items
        ],
    )
