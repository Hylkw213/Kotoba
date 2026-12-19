"""For the processes the api starts with `multiprocessing`."""

from __future__ import annotations

import multiprocessing
import os
import threading


def exit_with_parent() -> None:
    """Initializer of every such process: ends it when the api is gone.
    After a clean stop they end anyway, but a killed api leaves them waiting
    forever: each worker holds the pool's pipe open itself, so it never sees it
    close. On Windows such a leftover also keeps Kotoba's Python files locked,
    which made the setup after an update fail (#119)."""
    parent = multiprocessing.parent_process()
    if parent is None:
        return

    def wait() -> None:
        parent.join()
        os._exit(0)

    threading.Thread(target=wait, name="exit-with-parent", daemon=True).start()
