"""Entrypoint for every engine container: `python -m common.run`.

Reads `ENGINE_MODULE` (e.g. "kokoro.engine") for the concrete `Backend`
class, `ENGINE_PORT` for the port and `ENGINE_HOST` for the address to
bind (or `ENGINE_UDS`, a unix socket path, which replaces both), builds the FastAPI app via `create_app`, and serves it with uvicorn.
`ENGINE_HOST` defaults to 0.0.0.0, which a container needs; the desktop
app runs the engine natively and passes 127.0.0.1 so it isn't reachable
from the network. `ENGINE_PORT=0` (the desktop app on Windows) binds a
free port first thing and reports it on stdout (`common/listen.py`).
"""

from __future__ import annotations

import os

from common import cpu_memory, listen

cpu_memory.limit()  # before anything imports torch or starts a thread

# ENGINE_PORT=0 (the desktop app on Windows): bind and report the port now,
# before the slow imports below, so it's never left free (common/listen.py).
_early_sock = (
    listen.bind_and_report(os.environ.get("ENGINE_HOST", "127.0.0.1"))
    if os.environ.get("ENGINE_PORT") == "0" and not os.environ.get("ENGINE_UDS")
    else None
)

import importlib  # noqa: E402
import logging  # noqa: E402
import sys  # noqa: E402

import uvicorn  # noqa: E402

from common.server import create_app  # noqa: E402

logging.basicConfig(level=logging.INFO)
# An always-on server (issue #166) shows this file in Settings > Server.
_log_file = os.environ.get("KOTOBA_LOG_FILE")
if _log_file:
    from logging.handlers import RotatingFileHandler

    _handler = RotatingFileHandler(_log_file, maxBytes=5_000_000, backupCount=1, encoding="utf-8")
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.getLogger().addHandler(_handler)
    for _name in ("httpx", "httpx2"):  # a line for every voice file
        logging.getLogger(_name).setLevel(logging.WARNING)
logger = logging.getLogger("common.run")


def main() -> None:
    module_name = os.environ.get("ENGINE_MODULE")
    if not module_name:
        logger.error("ENGINE_MODULE env var not set (e.g. 'kokoro.engine')")
        sys.exit(1)
    port = int(os.environ.get("ENGINE_PORT", "8100"))
    host = os.environ.get("ENGINE_HOST", "0.0.0.0")

    module = importlib.import_module(module_name)
    backend = module.Backend()
    app = create_app(backend)

    uds = os.environ.get("ENGINE_UDS")
    if uds:
        # Desktop app (ADR 0030): a unix socket, no TCP port at all.
        uvicorn.run(app, uds=uds)
    elif _early_sock is not None:
        # Desktop app on Windows (ADR 0037): the port bound above.
        uvicorn.Server(uvicorn.Config(app)).run(sockets=[_early_sock])
    else:
        # With a log file, uvicorn's messages go the way of all others.
        uvicorn.run(app, host=host, port=port, **({"log_config": None, "access_log": False} if _log_file else {}))


if __name__ == "__main__":
    main()
