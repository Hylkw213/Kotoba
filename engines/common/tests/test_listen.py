"""common.listen: bind a free loopback port first, report it on stdout."""

from __future__ import annotations

import os
import socket
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from common import listen  # noqa: E402


def test_bind_and_report_prints_the_bound_port(capsys):
    sock = listen.bind_and_report("127.0.0.1")
    try:
        port = sock.getsockname()[1]
        assert capsys.readouterr().out == f"KOTOBA_LISTENING port={port}\n"
        # Already listening: a client can connect right away.
        socket.create_connection(("127.0.0.1", port), timeout=2).close()
    finally:
        sock.close()


def test_the_api_copy_is_the_same_code():
    # apps/api/app/serve.py carries a copy (the api doesn't import engines).
    import inspect
    from pathlib import Path

    api = (Path(__file__).resolve().parents[3] / "apps" / "api" / "app" / "serve.py").read_text(encoding="utf-8")
    assert inspect.getsource(listen.bind_and_report) in api
