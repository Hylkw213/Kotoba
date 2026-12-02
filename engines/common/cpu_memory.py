"""Keeps an engine's CPU memory from growing with every request.

Two things grew a Kokoro engine from 5.9 to 13.8 GB over an hour of CPU
synthesis:

- oneDNN's kernel cache. On CPU, PyTorch runs the model's convolutions and
  LSTMs through oneDNN, which keeps every kernel it builds -- with its own
  reordered copy of the weights -- per input shape, up to 1024 of them.
  Every chunk of a book is a different length, so each one added more (one
  text repeated stayed flat). 64 entries hold the memory where it starts at
  the same speed: chunks rarely repeat a shape, so the big cache was mostly
  misses anyway. `ONEDNN_PRIMITIVE_CACHE_CAPACITY` is read once, when oneDNN
  loads, so [limit] must run before torch is imported.
- glibc's per-thread heaps. Requests run on the server's thread pool (up to
  40 threads); glibc gives threads heaps of their own (up to 8 per core)
  and keeps what a request freed in that heap for later, so the engine held
  136 heaps with 5.2 GB in them after 15 minutes. [limit] allows two heaps
  (two requests at a time is what the api sends), and [trim] hands the
  free pages back after each request.

`common.run` calls [limit] first thing; the server calls [trim]. A value
already in the environment wins over [limit]'s, and both are no-ops where
there is no glibc.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
from collections.abc import MutableMapping

CAPACITY = 64
ARENAS = 2
_M_ARENA_MAX = -8  # mallopt parameter, from glibc's malloc.h

_libc: ctypes.CDLL | None | bool = False  # False: not looked up yet


def _glibc() -> ctypes.CDLL | None:
    global _libc
    if _libc is False:
        try:
            lib = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6")
            lib.malloc_trim  # noqa: B018 - glibc only
            lib.mallopt  # noqa: B018
            _libc = lib
        except (OSError, AttributeError):
            _libc = None
    return _libc  # type: ignore[return-value]


def limit(env: MutableMapping[str, str] = os.environ) -> None:
    env.setdefault("ONEDNN_PRIMITIVE_CACHE_CAPACITY", str(CAPACITY))
    lib = _glibc()
    if lib is not None and "MALLOC_ARENA_MAX" not in env:
        lib.mallopt(_M_ARENA_MAX, ARENAS)


def trim() -> None:
    """Gives freed heap memory back to the system (a few ms)."""
    lib = _glibc()
    if lib is not None:
        lib.malloc_trim(0)
