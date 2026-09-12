"""Entrypoint for every engine container: `python -m common.run`.

Reads `ENGINE_MODULE` (e.g. "kokoro.engine") for the concrete `Backend`
class and `ENGINE_PORT` for the port to bind, builds the FastAPI app via
`create_app`, and serves it with uvicorn.
"""

from __future__ import annotations

import importlib
import logging
import os
import sys

import uvicorn

from common.server import create_app

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("common.run")


def main() -> None:
    module_name = os.environ.get("ENGINE_MODULE")
    if not module_name:
        logger.error("ENGINE_MODULE env var not set (e.g. 'kokoro.engine')")
        sys.exit(1)
    port = int(os.environ.get("ENGINE_PORT", "8100"))

    module = importlib.import_module(module_name)
    backend = module.Backend()
    app = create_app(backend)

    uvicorn.run(app, host="0.0.0.0", port=port)


if __name__ == "__main__":
    main()
