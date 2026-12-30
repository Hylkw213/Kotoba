"""How the desktop app starts the api: `python -m app.serve --uds <socket>`,
or on Windows `--host 127.0.0.1`, a loopback port it picks and binds itself
(ADR 0037).

Not uvicorn's own command, because the window waits for this (ADR 0057): it
leaves out what a start doesn't need, about a fifth of the time.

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

import contextlib
import gc
import importlib
import json
import os
import pkgutil
import select
import signal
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


def wait_for_launch(path: str) -> list[str]:
    """`--wait <socket>`: the desktop app's launcher starts this together with
    Electron, to have the code loaded by the time the app knows what to run
    (apps/desktop/build/launcher.sh, src/earlyapi.js; ADR 0057). Until the app
    says so on that socket nothing of the user's is touched. Returns the
    arguments, with the environment and the output set to what the app gave."""
    electron = os.getppid()
    with contextlib.suppress(OSError):
        os.setsid()  # a process group of its own, which the app signals
    # A shell script starts its background programs with these ignored, and
    # what the api runs would inherit that.
    signal.signal(signal.SIGINT, signal.default_int_handler)
    signal.signal(signal.SIGQUIT, signal.SIG_DFL)
    with socket.socket(socket.AF_UNIX) as sock:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)
        old = os.umask(0o177)
        sock.bind(path)
        os.umask(old)
        sock.listen(1)
        # A failure here comes again when `app.main` is imported, and is told then.
        with contextlib.suppress(Exception):
            preload()
        asked = False
        while not asked and os.getppid() == electron:
            asked = bool(select.select([sock], [], [], 1.0)[0])
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)
        if not asked:
            sys.exit(0)  # Electron ended first
        desktop, _ = sock.accept()
    with desktop.makefile("rb") as lines:
        line = lines.readline()
    if not line.endswith(b"\n"):
        sys.exit(0)  # not needed after all
    launch = json.loads(line)
    os.environ.clear()
    os.environ.update(launch["env"])
    os.dup2(desktop.fileno(), 1)
    os.dup2(desktop.fileno(), 2)
    desktop.close()
    return launch["args"]


def preload() -> None:
    """What `app.main` imports, but not `app.main` itself: that reads the
    environment, which isn't there yet."""
    importlib.import_module("uvicorn")
    importlib.import_module("app.startup")
    routers = importlib.import_module("app.routers")
    for module in pkgutil.iter_modules(routers.__path__, "app.routers."):
        importlib.import_module(module.name)


def main(argv: list[str]) -> None:
    # Importing makes a great many objects and hardly any garbage: looking for
    # that again and again is wasted, now and (`freeze`) in every later round.
    gc.disable()
    # httpx's command line program, with rich and pygments: it does without.
    sys.modules.setdefault("httpx._main", None)  # pyright: ignore[reportArgumentType] -- None is how sys.modules says "not there"
    if "--wait" in argv:
        argv = wait_for_launch(argv[argv.index("--wait") + 1])

    uds = argv[argv.index("--uds") + 1] if "--uds" in argv else None
    host = argv[argv.index("--host") + 1] if "--host" in argv else "127.0.0.1"
    sock = None if uds else bind_and_report(host)

    import uvicorn

    from app.main import app

    gc.freeze()
    gc.enable()

    server = uvicorn.Server(uvicorn.Config(app, uds=uds))
    server.run(sockets=[sock] if sock else None)
    if not server.started:
        sys.exit(3)  # as uvicorn's own command does


if __name__ == "__main__":
    main(sys.argv[1:])
