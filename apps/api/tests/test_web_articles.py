"""Web articles and feeds (#140). No test reaches the network: the fetcher's
address check is tested against a local server, the rest with a fake `fetch`."""

from __future__ import annotations

import asyncio
import io
import zipfile

import httpx
import pytest
from PIL import Image

from app.services import articles, feeds, web_fetch
from app.services.web_fetch import FetchError, Fetched

SENTENCE = "This is a sentence of the article that is long enough to be read aloud. "
PAGE = f"""<html lang="en"><head><title>A walk - Example</title><meta property="og:title" content="A walk">
<meta property="og:site_name" content="Example"></head><body><nav><a href="/">Home</a></nav><article><h1>A walk</h1>
<p>Call <code>go()</code> to start & walk. {SENTENCE * 4}</p><h2>Second part</h2><p onclick="x()">{SENTENCE * 4}</p>
<pre><code>line one
line two</code></pre><script>alert(1)</script><img src="/pic.png" alt="A hill"><p>{SENTENCE * 4}</p></article></body></html>"""
FULL_TEXT = f"<p>{SENTENCE * 30}</p>"
RSS = f"""<?xml version="1.0"?><rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>
<title>Example feed</title><link>https://example.com/</link>
<item><title>Old</title><link>https://example.com/old?utm_source=rss</link><guid>1</guid><description>&lt;b&gt;Short&lt;/b&gt; text</description><pubDate>Mon, 01 Dec 2026 10:00:00 GMT</pubDate></item>
<item><title>New</title><link>https://example.com/new</link><guid>2</guid><content:encoded><![CDATA[{FULL_TEXT}]]></content:encoded><pubDate>Tue, 02 Dec 2026 10:00:00 GMT</pubDate></item>
</channel></rss>"""
ATOM = """<feed xmlns="http://www.w3.org/2005/Atom"><title>Atom feed</title><id>x</id><updated>2026-12-01T00:00:00Z</updated>
<entry><title>Entry</title><id>a</id><link href="/entry"/><updated>2026-12-01T00:00:00Z</updated><summary>Hi</summary></entry></feed>"""


def _png() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (80, 80), "green").save(out, "PNG")
    return out.getvalue()


SITE = {
    "https://example.com/walk": ("text/html", PAGE.encode()),
    "https://example.com/old?utm_source=rss": ("text/html", PAGE.encode()),
    "https://example.com/pic.png": ("image/png", _png()),
    "https://example.com/feed": ("application/rss+xml", RSS.encode()),
    "https://example.com/atom": ("text/xml", ATOM.encode()),
    "https://example.com/": ("text/html", b'<html><head><link rel="alternate" type="application/rss+xml" href="/feed"></head></html>'),
    "https://example.com/empty": ("text/html", b"<html><body><div id=root></div><script src=x></script></body></html>"),
    "https://example.com/paid": (
        "text/html",
        PAGE.replace("</head>", '<script type="application/ld+json">{"isAccessibleForFree": "False"}</script></head>').encode(),
    ),
    "https://example.com/moved": ("text/html", b'<meta http-equiv="refresh" content="0; url=/walk">'),
    "https://example.com/doc.pdf": ("application/pdf", b"%PDF-1.7"),
}


@pytest.fixture
def site(monkeypatch):
    asked: list[str] = []

    async def fetch(client, url, *, max_bytes, accept="*/*"):
        asked.append(url)
        if url not in SITE:
            raise FetchError("This page doesn't exist (error 404).")
        kind, body = SITE[url]
        return Fetched(url=url, content=body, content_type=kind, headers={"content-type": kind})

    monkeypatch.setattr(web_fetch, "fetch", fetch)
    return asked


# -- fetching -----------------------------------------------------------------


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "10.0.0.1", "192.168.1.1", "172.16.0.1", "169.254.169.254", "100.64.0.1", "0.0.0.0", "224.0.0.1",
     "::1", "::", "fe80::1%eth0", "fc00::1", "::ffff:127.0.0.1", "64:ff9b::7f00:1", "2002:7f00:1::", "ff02::1"],
)
def test_private_addresses_are_refused(address):
    assert not web_fetch.is_public_address(address)


@pytest.mark.parametrize("address", ["1.1.1.1", "2606:4700:4700::1111", "::ffff:1.1.1.1", "64:ff9b::101:101"])
def test_public_addresses_are_allowed(address):
    assert web_fetch.is_public_address(address)


@pytest.mark.parametrize("link", ["", "file:///etc/passwd", "javascript:alert(1)", "ftp://e.com/", "https://", "https://a:b@e.com/", "http://[::1"])
def test_bad_links(link):
    with pytest.raises(FetchError):
        web_fetch.clean_url(link)


def test_clean_url_and_key():
    assert web_fetch.clean_url(" example.com/a#top ") == "https://example.com/a"
    assert web_fetch.url_key("http://Example.com/a/?utm_source=x&id=1") == web_fetch.url_key("https://example.com/a?id=1")
    assert web_fetch.url_key("https://e.com/a?id=1") != web_fetch.url_key("https://e.com/a?id=2")


class _Server:
    """A tiny HTTP server that counts connections."""

    def __init__(self, reply: bytes):
        self.reply, self.connections = reply, 0

    async def __aenter__(self):
        async def handle(reader, writer):
            self.connections += 1
            await reader.readuntil(b"\r\n\r\n")
            writer.write(self.reply)
            await writer.drain()
            writer.close()

        self.server = await asyncio.start_server(handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *exc):
        self.server.close()


def _reply(status: str, *headers: str, body: bytes = b"") -> bytes:
    return ("\r\n".join([f"HTTP/1.1 {status}", f"content-length: {len(body)}", "connection: close", *headers]) + "\r\n\r\n").encode() + body


async def test_local_server_is_never_contacted():
    async with _Server(_reply("200 OK", body=b"secret")) as server, web_fetch.new_client() as client:
        for host in ("127.0.0.1", "localhost", "[::ffff:127.0.0.1]"):
            with pytest.raises(FetchError, match="local or private"):
                await web_fetch.fetch(client, f"http://{host}:{server.port}/", max_bytes=100)
        assert server.connections == 0


async def test_redirect_to_a_private_address_is_refused(monkeypatch):
    # "public.test" stands for a public site; only it may reach the server.
    async with _Server(b"") as inner:
        async with _Server(_reply("302 Found", f"location: http://127.0.0.1:{inner.port}/")) as outer:
            _allow_test_host(monkeypatch)
            async with web_fetch.new_client() as client:
                with pytest.raises(FetchError, match="local or private"):
                    await web_fetch.fetch(client, f"http://public.test:{outer.port}/", max_bytes=100)
            assert (outer.connections, inner.connections) == (1, 0)


def _allow_test_host(monkeypatch):
    """public.test resolves to a marker address that counts as public and
    leads to the local server."""
    real_resolve, real_public = web_fetch._resolve, web_fetch.is_public_address

    async def resolve(host, port):
        return ["127.0.0.2"] if host == "public.test" else await real_resolve(host, port)

    monkeypatch.setattr(web_fetch, "_resolve", resolve)
    monkeypatch.setattr(web_fetch, "is_public_address", lambda a: a == "127.0.0.2" or real_public(a))
    real_connect = web_fetch.httpcore.AnyIOBackend.connect_tcp

    async def connect(self, host, port, **kw):
        return await real_connect(self, "127.0.0.1" if host == "127.0.0.2" else host, port, **kw)

    monkeypatch.setattr(web_fetch.httpcore.AnyIOBackend, "connect_tcp", connect)


async def test_dead_address_does_not_hold_up_a_working_one(monkeypatch):
    dead = ["2606:4700::1", "2606:4700::2", "2606:4700::3"]
    _allow_test_host(monkeypatch)

    async def resolve(host, port):
        return [*dead, "127.0.0.2"]

    monkeypatch.setattr(web_fetch, "_resolve", resolve)
    real_connect = web_fetch.httpcore.AnyIOBackend.connect_tcp

    async def connect(self, host, port, **kw):
        if host in dead:
            await asyncio.sleep(60)
        return await real_connect(self, host, port, **kw)

    monkeypatch.setattr(web_fetch.httpcore.AnyIOBackend, "connect_tcp", connect)
    async with _Server(_reply("200 OK", body=b"hello")) as server, web_fetch.new_client() as client:
        async with asyncio.timeout(5):
            got = await web_fetch.fetch(client, f"http://public.test:{server.port}/", max_bytes=100)
    assert got.content == b"hello"


async def test_size_limit_and_status(monkeypatch):
    _allow_test_host(monkeypatch)
    async with web_fetch.new_client() as client:
        async with _Server(_reply("200 OK", body=b"x" * 5000)) as server:
            with pytest.raises(FetchError, match="too large"):
                await web_fetch.fetch(client, f"http://public.test:{server.port}/", max_bytes=1000)
        async with _Server(_reply("403 Forbidden")) as server:
            with pytest.raises(FetchError, match="login"):
                await web_fetch.fetch(client, f"http://public.test:{server.port}/", max_bytes=1000)


# -- articles -----------------------------------------------------------------


def _page(name: str) -> Fetched:
    kind, body = SITE[f"https://example.com/{name}"]
    return Fetched(url=f"https://example.com/{name}", content=body, content_type=kind, headers={})


async def test_article_epub(site, tmp_path):
    article = await articles.fetch_article(None, "https://example.com/walk")
    await articles.fetch_images(None, article)
    path = tmp_path / "a.epub"
    articles.write_epub(article, path)
    with zipfile.ZipFile(path) as zf:
        assert zf.namelist()[0] == "mimetype"
        text = zf.read("OEBPS/article.xhtml").decode()
        assert zf.read("OEBPS/image0.png") == _png()
    assert text.count("A walk") == 2  # <title> and <h1>, not a second heading
    assert "Call go() to start &amp; walk." in text  # inline code stays in its sentence
    assert '<pre class="kotoba-code">line one\nline two</pre>' in text
    assert "alert" not in text and "onclick" not in text and "Home" not in text
    assert (article.site, article.language) == ("Example", "en")


def test_article_in_several_blocks_is_whole():
    block = '<div class="ad">Buy</div><div class="post-content">{}</div>'
    parts = [f"<p>Part {n} starts here. {SENTENCE * 6}</p>" for n in ("one", "two", "three")]
    html = f"<html><body><article><h1>T</h1>{''.join(block.format(p) for p in parts)}</article></body></html>"
    article = articles.extract_article(Fetched("https://example.com/x", html.encode(), "text/html", {}))
    text = " ".join(article.body.itertext())
    assert -1 < text.find("Part one") < text.find("Part two") < text.find("Part three")


def test_plain_text_title_keeps_angle_brackets():
    atom = ATOM.replace("<title>Entry</title>", "<title>The &lt;video&gt; tag</title>")
    feed = feeds.parse_feed(Fetched("https://example.com/atom", atom.encode(), "text/xml", {}))
    assert feed.items[0].title == "The <video> tag"


@pytest.mark.parametrize(
    "name,message", [("empty", "JavaScript"), ("paid", "paywall"), ("doc.pdf", "PDF"), ("feed", "Feeds page"), ("gone", "404")]
)
async def test_unreadable_pages(client, site, name, message):
    res = await client.post("/api/articles", json={"url": f"https://example.com/{name}"})
    assert res.status_code == 422
    assert message in res.json()["detail"]
    assert (await client.get("/api/docs")).json() == []


async def _wait_ready(client, doc_id):
    for _ in range(300):
        doc = (await client.get(f"/api/docs/{doc_id}")).json()
        if doc["status"] in ("ready", "failed"):
            return doc
        await asyncio.sleep(0.1)
    raise AssertionError("not ready")


async def test_import_article_once(client, site):
    first, second = await asyncio.gather(
        client.post("/api/articles", json={"url": "https://example.com/walk"}),
        client.post("/api/articles", json={"url": "http://example.com/walk/?utm_source=x"}),
    )
    assert sorted((first.status_code, second.status_code)) == [200, 201]
    assert first.json()["id"] == second.json()["id"]
    doc = await _wait_ready(client, first.json()["id"])
    assert (doc["status"], doc["title"], doc["source_url"]) == ("ready", "A walk", "https://example.com/walk")
    text = (await client.get(f"/api/docs/{doc['id']}/text")).text
    assert "Call go() to start & walk." in text and "Second part" in text
    # In the Trash it doesn't count: adding the link again makes a new one.
    await client.delete(f"/api/docs/{doc['id']}")
    again = await client.post("/api/articles", json={"url": "https://example.com/walk"})
    assert again.status_code == 201 and again.json()["id"] != doc["id"]


async def test_page_that_only_redirects(client, site):
    res = await client.post("/api/articles", json={"url": "https://example.com/moved"})
    assert res.status_code == 201 and res.json()["source_url"] == "https://example.com/walk"


# -- feeds --------------------------------------------------------------------


async def test_feed_items_become_documents_on_request(client, site):
    # The site's own link finds its feed.
    feed = (await client.post("/api/feeds", json={"url": "https://example.com/"})).json()
    assert (feed["title"], feed["url"], feed["item_count"]) == ("Example feed", "https://example.com/feed", 2)
    items = (await client.get(f"/api/feeds/{feed['id']}/items")).json()
    assert [(i["title"], i["document_id"]) for i in items] == [("New", None), ("Old", None)]
    assert items[1]["summary"] == "Short text"
    assert (await client.get("/api/docs")).json() == []

    # The whole text is in the feed: the page isn't fetched.
    del site[:]
    new = await client.post(f"/api/feeds/{feed['id']}/items/{items[0]['id']}/document")
    assert new.status_code == 201 and site == []
    # Only a summary: the page is.
    old = await client.post(f"/api/feeds/{feed['id']}/items/{items[1]['id']}/document")
    assert old.status_code == 201 and site[0].startswith("https://example.com/old")

    assert (await client.post(f"/api/feeds/{feed['id']}/refresh")).status_code == 200
    items = (await client.get(f"/api/feeds/{feed['id']}/items")).json()
    assert [i["document_id"] for i in items] == [new.json()["id"], old.json()["id"]]

    assert (await client.delete(f"/api/feeds/{feed['id']}")).status_code == 204
    assert (await client.get("/api/feeds")).json() == []
    assert len((await client.get("/api/docs")).json()) == 2


async def test_atom_feed_and_adding_twice(client, site):
    res = await client.post("/api/feeds", json={"url": "https://example.com/atom"})
    items = (await client.get(f"/api/feeds/{res.json()['id']}/items")).json()
    assert [(i["title"], i["url"]) for i in items] == [("Entry", "https://example.com/entry")]
    again = await client.post("/api/feeds", json={"url": "https://example.com/atom"})
    assert (again.status_code, again.json()["id"]) == (200, res.json()["id"])


async def test_no_feed(client, site):
    res = await client.post("/api/feeds", json={"url": "https://example.com/walk"})
    assert res.status_code == 422 and "No feed" in res.json()["detail"]


def test_feed_text_is_never_opened_as_a_file(tmp_path):
    secret = tmp_path / "feed.xml"
    secret.write_text(RSS)
    page = Fetched(url="https://e.com/", content=str(secret).encode(), content_type="text/xml", headers={})
    assert feeds.parse_feed(page) is None
