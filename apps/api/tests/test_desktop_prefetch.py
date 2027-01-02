"""The desktop app's download of the text models (PREFETCH_PY in
apps/desktop/main.js). Here, because it needs NLTK."""

from __future__ import annotations

import os
import re
import socketserver
import subprocess
import sys
import threading
from pathlib import Path

MAIN_JS = Path(__file__).resolve().parents[2] / "desktop" / "main.js"


def _prefetch_py() -> str:
    found = re.search(r"const PREFETCH_PY =\n(.*?);\n", MAIN_JS.read_text(encoding="utf-8"), re.S)
    assert found
    return "".join(re.findall(r'"([^"]*)"', found[1]))


def test_the_text_models_come_through_a_web_proxy(tmp_path):
    """NLTK 3.10 refuses to: the voice could never be installed."""
    asked: list[bytes] = []

    class Proxy(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            asked.append(self.rfile.readline())
            self.wfile.write(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")

    (tmp_path / "wtpsplit_lite.py").write_text("SaT = str\n")
    env = {k: v for k, v in os.environ.items() if k.lower() not in ("no_proxy", "https_proxy", "nltk_allow_proxied_urlopen")}
    with socketserver.TCPServer(("127.0.0.1", 0), Proxy) as proxy:
        threading.Thread(target=proxy.serve_forever, daemon=True).start()
        done = subprocess.run(
            [sys.executable, "-c", _prefetch_py()],
            env={
                **env, "HTTPS_PROXY": f"http://127.0.0.1:{proxy.server_address[1]}",
                "PYTHONPATH": str(tmp_path), "NLTK_DATA": str(tmp_path / "nltk_data"),
            },
            capture_output=True, text=True, timeout=60,
        )
        proxy.shutdown()
    assert asked and asked[0].startswith(b"CONNECT raw.githubusercontent.com:443"), done.stderr
