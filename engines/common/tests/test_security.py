"""Engine Host/Origin/token guard (ADR 0029).

    uv run --python 3.12 --with pytest --with pydantic --with numpy \\
        --with fastapi --with httpx pytest engines/common/tests/test_security.py
"""

from __future__ import annotations

import os
import sys

from fastapi.testclient import TestClient

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from common.server import create_app  # noqa: E402

from test_voice_endpoints import _Plain  # noqa: E402

TOKEN = "engine-secret"


def _client(monkeypatch, token=TOKEN):
    if token:
        monkeypatch.setenv("ENGINE_TOKEN", token)
    else:
        monkeypatch.delenv("ENGINE_TOKEN", raising=False)
    return TestClient(create_app(_Plain()), base_url="http://127.0.0.1:8101")


def test_bad_host_421(monkeypatch):
    c = _client(monkeypatch)
    assert c.get("/health", headers={"Host": "evil.com"}).status_code == 421


def test_cross_site_origin_and_fetch_site_403(monkeypatch):
    c = _client(monkeypatch)
    h = {"Authorization": f"Bearer {TOKEN}"}
    assert c.get("/info", headers={**h, "Origin": "http://evil.com"}).status_code == 403
    assert c.get("/info", headers={**h, "Sec-Fetch-Site": "cross-site"}).status_code == 403


def test_token_required_except_health(monkeypatch):
    c = _client(monkeypatch)
    assert c.get("/health").status_code == 200
    assert c.get("/info").status_code == 401
    assert c.get("/info", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert c.get("/info", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200
    assert c.post("/unload").status_code == 401


def test_no_token_configured_allows(monkeypatch):
    c = _client(monkeypatch, token=None)
    assert c.get("/info").status_code == 200
