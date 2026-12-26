"""`python -m app.serve --host 127.0.0.1`: the api on a loopback port it
picks and binds itself (the desktop app on Windows, ADR 0037).

The port is bound before anything else is imported and reported on stdout
as ``KOTOBA_LISTENING port=<n>``, which the desktop app reads
(apps/desktop/src/procs.js); the app then serves on that same socket. See
engines/common/listen.py for why: a port picked by the desktop app and
bound by python seconds later could be taken by another local program in
between, which would then receive the launch token. ``bind_and_report``
is a copy of the one there (the api doesn't import `engines`;
scripts/check-schema-mirror.sh checks they match).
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


def main(argv: list[str]) -> None:
    host = argv[argv.index("--host") + 1] if "--host" in argv else "127.0.0.1"
    sock = bind_and_report(host)

    import uvicorn

    uvicorn.Server(uvicorn.Config("app.main:app")).run(sockets=[sock])


if __name__ == "__main__":
    main(sys.argv[1:])
