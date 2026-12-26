"""JSON request bodies that hold only text Kotoba can store and send (#262).

JSON allows a lone UTF-16 surrogate (`"\\ud800"`), and Python's `json.loads`
turns it into a `str` that can't be encoded as UTF-8. Such a string made
SQLite, or the 422 that echoes the input back, fail with a 500. Every router
uses `StrictJSONRoute` (`tests/test_json_body.py` checks this), and a body
holding one is turned away when it is read, as invalid JSON: FastAPI's own
422 `json_invalid`, before any handler sees it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import Request, Response
from fastapi.routing import APIRoute

_SURROGATE = re.compile("[\ud800-\udfff]")
# Every surrogate `json.loads` leaves in a `str` was lone: it joins a pair
# into one character. Where one is written in the body (for the error's
# position): a high one with no low one after it, or a low one on its own.
_HIGH, _LOW = r"\\u[dD][89abAB][0-9a-fA-F]{2}", r"\\u[dD][c-fC-F][0-9a-fA-F]{2}"
_ESCAPE = re.compile(f"{_HIGH}(?!{_LOW})|(?<!{_HIGH}){_LOW}")

MESSAGE = "A string holds a lone surrogate, which isn't valid Unicode text"


def without_surrogates(text: str) -> str:
    """`text` with each lone surrogate turned into U+FFFD."""
    return _SURROGATE.sub("\ufffd", text)


def _has_surrogate(value: Any) -> bool:
    if isinstance(value, str):
        return _SURROGATE.search(value) is not None
    if isinstance(value, dict):
        return any(_has_surrogate(k) or _has_surrogate(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_has_surrogate(v) for v in value)
    return False


def loads(body: bytes | str) -> Any:
    """`json.loads`, raising `json.JSONDecodeError` for a lone surrogate."""
    value = json.loads(body)
    if _has_surrogate(value):
        doc = body.decode("utf-8", "replace") if isinstance(body, bytes) else body
        found = _ESCAPE.search(doc)
        raise json.JSONDecodeError(MESSAGE, doc, found.start() if found else 0)
    return value


class _StrictJSONRequest(Request):
    async def json(self) -> Any:
        if not hasattr(self, "_json"):
            self._json = loads(await self.body())
        return self._json


class StrictJSONRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def strict(request: Request) -> Response:
            return await handler(_StrictJSONRequest(request.scope, request.receive))

        return strict
