"""A log file for an always-on server (issue #166), next to what the process
prints: Settings > Server shows it. Only with `KOTOBA_LOG_FILE`; the desktop
app keeps its own logs of what this prints."""
from __future__ import annotations

import logging
import os
from logging.handlers import RotatingFileHandler


def start() -> None:
    path = os.environ.get("KOTOBA_LOG_FILE")
    if not path:
        return
    try:
        handler = RotatingFileHandler(path, maxBytes=5_000_000, backupCount=1, encoding="utf-8")
    except OSError as exc:
        logging.getLogger(__name__).warning("no log file: %s", exc)
        return
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    # uvicorn's own messages (a request that failed) don't reach the root
    # logger. Its line per request is left out.
    logging.getLogger("uvicorn").addHandler(handler)
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(min(root.level, logging.INFO))
    for name in ("httpx", "httpx2"):  # a line for every poll of an engine
        logging.getLogger(name).setLevel(logging.WARNING)
