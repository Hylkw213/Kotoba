"""Download an engine's model weights into HF_HOME without loading the GPU.

Used by `just models` / `scripts/download-models.sh`, run once per engine
image so `HF_HUB_OFFLINE=1` can be set afterwards for normal operation.

Usage inside an engine container:
    python -m common.prefetch
Requires `ENGINE_MODULE` env var naming the concrete backend module, e.g.
`ENGINE_MODULE=kokoro.engine` with a `Backend` class in it (see `run.py` for
the same convention).
"""

from __future__ import annotations

import importlib
import logging
import os
import sys

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("common.prefetch")


def main() -> None:
    module_name = os.environ.get("ENGINE_MODULE")
    if not module_name:
        logger.error("ENGINE_MODULE env var not set (e.g. 'kokoro.engine')")
        sys.exit(1)
    module = importlib.import_module(module_name)
    backend = module.Backend()
    logger.info("prefetching weights for engine_id=%s", backend.engine_id)
    backend.prefetch()
    logger.info("done")


if __name__ == "__main__":
    main()
