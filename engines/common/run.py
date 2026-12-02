"""Entrypoint for every engine container: `python -m common.run`.

Reads `ENGINE_MODULE` (e.g. "kokoro.engine") for the concrete `Backend`
class, `ENGINE_PORT` for the port and `ENGINE_HOST` for the address to
bind (or `ENGINE_UDS`, a unix socket path, which replaces both), builds the FastAPI app via `create_app`, and serves it with uvicorn.
`ENGINE_HOST` defaults to 0.0.0.0, which a container needs; the desktop
app runs the engine natively and passes 127.0.0.1 so it isn't reachable
from the network.
"""

from __future__ import annotations

from common import cpu_memory

cpu_memory.limit()  # before anything imports torch or starts a thread

import importlib  # noqa: E402
import logging  # noqa: E402
import os  # noqa: E402
import sys  # noqa: E402

import uvicorn  # noqa: E402

from common.server import create_app  # noqa: E402

logging.basicConfig(level=logging.INFO)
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
    else:
        uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
