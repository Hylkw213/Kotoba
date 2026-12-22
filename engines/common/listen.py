"""A loopback port picked and bound by the process that serves on it.

The desktop app on Windows (ADR 37) can't use unix sockets, so the api and
the engine serve on loopback ports. Picking a free port in the app and
handing the number to python left the port unbound for seconds (python
startup, imports) -- time in which another local program could take it
and receive the launch token. Instead the process binds port 0 itself,
first thing, and reports the port the OS chose on stdout as
``KOTOBA_LISTENING port=<n>``; the desktop app reads it from there
(apps/desktop/src/procs.js). ``SO_EXCLUSIVEADDRUSE`` keeps any other
socket, of any user, from binding the same port while we hold it.

apps/api/app/serve.py has a copy of `bind_and_report` (the api doesn't
import `engines`); keep them the same (scripts/check-schema-mirror.sh checks).
"""

from __future__ import annotations

import socket
import sys

MARKER = "KOTOBA_LISTENING"


def bind_and_report(host: str) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):  # Windows only
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)  # pyright: ignore[reportAttributeAccessIssue] -- exists on Windows only
    sock.bind((host, 0))
    sock.listen(2048)
    print(f"{MARKER} port={sock.getsockname()[1]}", file=sys.stdout, flush=True)
    return sock
