"""Fetches a web page, image or feed for the articles and feeds feature (#140).

Links come from feeds and pages nobody here controls, so every connection is
checked, not just the link: `_GuardedBackend` resolves the host itself,
refuses it if any of its addresses is not a public one, and connects to the
address it checked. That covers redirects (each hop is a new connection) and
a name that resolves differently the second time. Certificates are still
checked against the host name. Proxy settings from the environment are
ignored, because a proxy would do the resolving instead.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Iterable
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpcore
import httpx

MAX_PAGE_BYTES = 10 * 1024 * 1024
MAX_IMAGE_BYTES = 5 * 1024 * 1024
TOTAL_TIMEOUT_S = 30.0
MAX_REDIRECTS = 5
MAX_ADDRESSES = 6
NEXT_ADDRESS_AFTER_S = 0.25

USER_AGENT = "Mozilla/5.0 (compatible; Kotoba; +https://github.com/Hylkw213/Kotoba)"

_NAT64 = ipaddress.ip_network("64:ff9b::/96")


class FetchError(Exception):
    """The link can't be fetched; the message is meant for the user."""


class _BlockedAddress(httpcore.ConnectError):
    pass


@dataclass
class Fetched:
    url: str  # after redirects
    content: bytes
    content_type: str  # lower case, without parameters
    headers: dict[str, str]


def is_public_address(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address):
        # An IPv4 address in an IPv6 one goes to the IPv4 address.
        inner = ip.ipv4_mapped or ip.sixtofour
        if inner is None and ip in _NAT64:
            inner = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if inner is not None:
            return is_public_address(str(inner))
        if ip.teredo is not None or ip.is_site_local:
            return False
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


async def _resolve(host: str, port: int) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


def _alternate_families(addresses: list[str]) -> list[str]:
    """IPv6 and IPv4 in turn, starting with the first one's kind."""
    first = [a for a in addresses if (":" in a) == (":" in addresses[0])]
    other = [a for a in addresses if a not in first]
    mixed = [a for pair in zip(first, other) for a in pair]
    return mixed + [a for a in addresses if a not in mixed]


class _GuardedBackend(httpcore.AsyncNetworkBackend):
    def __init__(self) -> None:
        self._inner: httpcore.AsyncNetworkBackend = httpcore.AnyIOBackend()  # pyright: ignore[reportAttributeAccessIssue] -- httpcore types it as its stand-in for a missing anyio

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        try:
            addresses = await _resolve(host, port)
        except (OSError, UnicodeError) as exc:
            raise httpcore.ConnectError(f"can't resolve {host}") from exc
        if not addresses or not all(is_public_address(a) for a in addresses):
            raise _BlockedAddress(f"{host} is not a public address")
        # All at nearly the same time, first one wins: with a broken IPv6
        # route, trying them in turn waits for a timeout on each.
        errors: list[Exception] = []

        async def attempt(address: str) -> httpcore.AsyncNetworkStream | None:
            try:
                return await self._inner.connect_tcp(
                    address, port, timeout=timeout, local_address=local_address, socket_options=socket_options
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                errors.append(exc)
                return None

        waiting = _alternate_families(addresses)[:MAX_ADDRESSES]
        running: set[asyncio.Task] = set()
        winner: httpcore.AsyncNetworkStream | None = None
        try:
            while winner is None and (waiting or running):
                if waiting:
                    running.add(asyncio.create_task(attempt(waiting.pop(0))))
                done, running = await asyncio.wait(
                    running, timeout=NEXT_ADDRESS_AFTER_S if waiting else None, return_when=asyncio.FIRST_COMPLETED
                )
                for task in done:
                    stream = task.result()
                    if winner is None:
                        winner = stream
                    elif stream is not None:
                        await stream.aclose()
        finally:
            for task in running:
                task.cancel()
            for late in await asyncio.gather(*running, return_exceptions=True):
                if isinstance(late, httpcore.AsyncNetworkStream):
                    await late.aclose()
        if winner is None:
            raise errors[-1]
        return winner

    async def connect_unix_socket(self, *args, **kwargs) -> httpcore.AsyncNetworkStream:
        raise _BlockedAddress("unix sockets are not allowed")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def _transport() -> httpx.AsyncBaseTransport:
    transport = httpx.AsyncHTTPTransport(trust_env=False)
    # httpx has no public way to pass a network backend; `test_web_fetch.py`
    # fails if an httpx update makes this stop working.
    transport._pool._network_backend = _GuardedBackend()
    return transport


def new_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=_transport(),
        trust_env=False,
        follow_redirects=True,
        max_redirects=MAX_REDIRECTS,
        timeout=httpx.Timeout(15.0),
        headers={"user-agent": USER_AGENT, "accept-language": "en,*;q=0.5"},
    )


def clean_url(raw: str) -> str:
    """The link as typed, checked and completed. Raises `FetchError`."""
    raw = raw.strip()
    if raw and "://" not in raw and not raw.lower().startswith(("javascript:", "data:", "file:", "mailto:")):
        raw = f"https://{raw}"
    try:
        parts = urlsplit(raw)
        host, _port = parts.hostname, parts.port
    except ValueError:
        raise FetchError("That isn't a valid link.") from None
    if parts.scheme not in ("http", "https") or not host or " " in raw or len(raw) > 4000:
        raise FetchError("That isn't a valid link. It should start with https://.")
    if parts.username is not None or parts.password is not None:
        raise FetchError("Links with a user name or password in them aren't supported.")
    return urlunsplit((parts.scheme, parts.netloc, parts.path or "/", parts.query, ""))


_TRACKING = {"fbclid", "gclid", "mc_cid", "mc_eid", "igshid"}


def url_key(url: str) -> str:
    """What two links to the same article have in common: no fragment, no
    tracking parameters, no trailing slash, http and https alike."""
    parts = urlsplit(url)
    query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING
    ]
    return urlunsplit(("https", parts.netloc.lower(), parts.path.rstrip("/"), urlencode(query), ""))


def _status_message(status: int) -> str:
    if status in (401, 402, 403):
        return f"The site refused to show this page (error {status}). It may need a login or a subscription, or block apps like Kotoba."
    if status in (404, 410):
        return f"This page doesn't exist (error {status})."
    if status == 429:
        return "The site says there were too many requests. Try again later."
    return f"The site answered with an error ({status})."


async def fetch(client: httpx.AsyncClient, url: str, *, max_bytes: int, accept: str = "*/*") -> Fetched:
    """GETs `url` with a limit on size (after decompression) and total time.
    Raises `FetchError`."""
    try:
        async with asyncio.timeout(TOTAL_TIMEOUT_S):
            async with client.stream("GET", url, headers={"accept": accept}) as res:
                if res.status_code >= 400:
                    raise FetchError(_status_message(res.status_code))
                kind = res.headers.get("content-type", "").split(";")[0].strip().lower()
                if kind == "application/pdf" and "text/html" in accept:
                    # Refused by its type anyway (`articles.check_is_page`).
                    return Fetched(url=str(res.url), content=b"", content_type=kind, headers=dict(res.headers))
                body = bytearray()
                async for part in res.aiter_bytes(64 * 1024):
                    body += part
                    if len(body) > max_bytes:
                        raise FetchError(f"This page is too large (over {max_bytes // (1024 * 1024)} MB).")
                return Fetched(
                    url=str(res.url),
                    content=bytes(body),
                    content_type=kind,
                    headers=dict(res.headers),
                )
    except TimeoutError:
        raise FetchError("The site took too long to answer.") from None
    except httpx.TimeoutException:
        raise FetchError("The site took too long to answer.") from None
    except httpx.TooManyRedirects:
        raise FetchError("This link keeps redirecting.") from None
    except httpx.UnsupportedProtocol:
        raise FetchError("This link leads to something that isn't a web page.") from None
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        cause: BaseException | None = exc
        while cause is not None:
            if isinstance(cause, _BlockedAddress):
                raise FetchError("This link leads to a local or private address, which Kotoba doesn't open.") from None
            cause = cause.__cause__ or cause.__context__
        raise FetchError("Couldn't reach the site. Check the link and your internet connection.") from None
