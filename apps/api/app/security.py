"""Host/Origin/token guard for the local API (ADR 0029).

A pure-ASGI middleware (not `BaseHTTPMiddleware`, which buffers/wraps
streaming responses and can break SSE). Rules, in order:

a. `Host` must be 127.0.0.1 or localhost (any port) or a hostname listed
   in the `KOTOBA_ALLOWED_HOSTS` env var (comma-separated, no ports), else 421 --
   stops DNS rebinding, where an attacker's hostname resolves to 127.0.0.1.
b. A present `Origin` must be http://127.0.0.1 or http://localhost on the
   same port as `Host`, else 403; `Sec-Fetch-Site: cross-site` -> 403.
   Stops CSRF from web pages in a normal browser. All methods.
c. If a token is configured, every `/api/*` path except `/api/health` needs
   `Authorization: Bearer <token>` (constant-time compare), else 401; so
   do the exact paths in `also` (the api: FastAPI's /docs, /redoc and
   /openapi.json, which live outside /api/).

apps/api/app/security.py and engines/common/security.py are the same
logic (differing only in the lines marked `# mirror: differs`); keep them
identical: scripts/check-schema-mirror.sh fails CI otherwise.
"""

from __future__ import annotations

import hmac
import logging
import os
from collections.abc import Callable
from urllib.parse import urlsplit

from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

_log = logging.getLogger(__name__)

ALLOWED_HOSTS = {"127.0.0.1", "localhost"}


def _extra_hosts(env_name: str) -> set[str]:
    """Extra hostnames (no port) from a comma-separated env var, e.g. the
    desktop's `kotoba` (its scheme handler sends `Host: kotoba` over the
    unix socket) or compose's `engine-kokoro`. Read per request."""
    return {h.strip().lower() for h in os.environ.get(env_name, "").split(",") if h.strip()}


def _split_host(value: str) -> tuple[str, int] | None:
    """`host[:port]` -> (lowercased host, port); port defaults to 80."""
    value = value.strip().lower()
    if not value or "@" in value or "/" in value:
        return None
    host, sep, port = value.partition(":")
    if sep:
        if not port.isdigit():
            return None
        return host, int(port)
    return host, 80


def _origin_ok(origin: str, host_port: int) -> bool:
    try:
        parts = urlsplit(origin)
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        return False
    return (
        parts.scheme == "http"
        and parts.hostname in ALLOWED_HOSTS
        and port == host_port
        and not parts.path
        and not parts.query
    )


class LocalGuardMiddleware:
    def __init__(self, app: ASGIApp, *, token: Callable[[], str | None], exempt: tuple[str, ...] = ("/api/health",), prefix: str = "/api/", also: tuple[str, ...] = (), hosts_env: str = "KOTOBA_ALLOWED_HOSTS") -> None:  # mirror: differs
        self.app = app
        self.get_token = token  # called per request, so tests/env changes apply
        self.exempt = exempt
        self.prefix = prefix
        self.also = also  # exact paths outside `prefix` that need the token too
        self.hosts_env = hosts_env

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}

        host = _split_host(headers.get("host", ""))
        if host is None or (host[0] not in ALLOWED_HOSTS and host[0] not in _extra_hosts(self.hosts_env)):
            await self._reject(scope, receive, send, 421, "Misdirected request")
            return

        origin = headers.get("origin")
        if (origin is not None and not _origin_ok(origin, host[1])) or headers.get("sec-fetch-site") == "cross-site":
            await self._reject(scope, receive, send, 403, "Forbidden origin")
            return

        token = self.get_token()
        if token and (scope["path"].startswith(self.prefix) or scope["path"] in self.also) and scope["path"] not in self.exempt:
            auth = headers.get("authorization", "")
            scheme, _, supplied = auth.partition(" ")
            if scheme.lower() != "bearer" or not hmac.compare_digest(supplied.strip().encode(), token.encode()):
                await self._reject(scope, receive, send, 401, "Unauthorized")
                return

        await self.app(scope, receive, send)

    @staticmethod
    async def _reject(scope: Scope, receive: Receive, send: Send, status: int, text: str) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        await PlainTextResponse(text, status_code=status)(scope, receive, send)


def warn_if_no_token(token: str | None) -> None:
    if not token:
        _log.warning("API token not set (KOTOBA_API_TOKEN): running without a token (dev mode); Host/Origin checks still apply")  # mirror: differs
