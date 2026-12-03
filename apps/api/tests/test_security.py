"""Host/Origin/token guard (ADR 0029). The `client` fixture talks to
http://127.0.0.1 with no token configured; tests set KOTOBA_API_TOKEN per
test (the middleware reads it per request)."""

from __future__ import annotations

import asyncio

from tests.conftest import read_sse

TOKEN = "s3cret-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


async def test_bad_host_gets_421(client):
    for host in ("evil.example.com", "127.0.0.1.evil.com", "localhost.evil.com:8000"):
        r = await client.get("/api/health", headers={"Host": host})
        assert r.status_code == 421, host


async def test_loopback_hosts_with_ports_allowed(client):
    for host in ("127.0.0.1:8000", "localhost", "localhost:1234"):
        r = await client.get("/api/health", headers={"Host": host})
        assert r.status_code == 200, host


async def test_cross_site_origin_403_on_get_and_post(client):
    r = await client.get("/api/docs", headers={"Origin": "http://evil.example.com"})
    assert r.status_code == 403
    r = await client.post("/api/synthesis/pause", headers={"Origin": "http://evil.example.com"})
    assert r.status_code == 403


async def test_origin_on_other_port_or_https_403(client):
    r = await client.get("/api/docs", headers={"Host": "127.0.0.1:8000", "Origin": "http://127.0.0.1:9999"})
    assert r.status_code == 403
    r = await client.get("/api/docs", headers={"Host": "127.0.0.1:8000", "Origin": "https://127.0.0.1:8000"})
    assert r.status_code == 403
    r = await client.get("/api/docs", headers={"Origin": "null"})
    assert r.status_code == 403


async def test_same_origin_allowed(client):
    r = await client.get("/api/docs", headers={"Host": "localhost:8000", "Origin": "http://localhost:8000"})
    assert r.status_code == 200


async def test_sec_fetch_site_cross_site_403(client):
    r = await client.get("/api/docs", headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403
    r = await client.get("/api/docs", headers={"Sec-Fetch-Site": "same-origin"})
    assert r.status_code == 200


async def test_token_set_missing_header_401(client, monkeypatch):
    monkeypatch.setenv("KOTOBA_API_TOKEN", TOKEN)
    assert (await client.get("/api/docs")).status_code == 401
    assert (await client.get("/api/docs", headers={"Authorization": "Bearer wrong"})).status_code == 401
    assert (await client.get("/api/docs", headers={"Authorization": TOKEN})).status_code == 401


async def test_token_set_correct_header_200(client, monkeypatch):
    monkeypatch.setenv("KOTOBA_API_TOKEN", TOKEN)
    r = await client.get("/api/docs", headers=AUTH)
    assert r.status_code == 200


async def test_fastapi_schema_pages_need_the_token_too(client, monkeypatch):
    # They sit outside /api/ but describe every endpoint (ADR 0037: on
    # Windows any local program can reach the api's port).
    monkeypatch.setenv("KOTOBA_API_TOKEN", TOKEN)
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert (await client.get(path)).status_code == 401, path
        assert (await client.get(path, headers=AUTH)).status_code == 200, path
    # The web app's own pages and client routes don't.
    assert (await client.get("/")).status_code != 401
    assert (await client.get("/docs-not-the-schema")).status_code != 401


async def test_health_exempt_from_token(client, monkeypatch):
    monkeypatch.setenv("KOTOBA_API_TOKEN", TOKEN)
    assert (await client.get("/api/health")).status_code == 200


async def test_token_unset_allows_requests(client, monkeypatch):
    monkeypatch.delenv("KOTOBA_API_TOKEN", raising=False)
    assert (await client.get("/api/docs")).status_code == 200


async def test_host_and_origin_still_checked_with_valid_token(client, monkeypatch):
    monkeypatch.setenv("KOTOBA_API_TOKEN", TOKEN)
    r = await client.get("/api/docs", headers={**AUTH, "Host": "evil.com"})
    assert r.status_code == 421
    r = await client.get("/api/docs", headers={**AUTH, "Origin": "http://evil.com"})
    assert r.status_code == 403


async def test_sse_with_token_streams_and_without_is_401(client, monkeypatch):
    monkeypatch.setenv("KOTOBA_API_TOKEN", TOKEN)
    assert (await client.get("/api/events")).status_code == 401

    # Publish repeatedly until the reader is done: a single fixed-delay
    # publish raced the SSE subscription being registered (flaky when the
    # app task started late) and the event was silently lost.
    async def publish_until_cancelled():
        while True:
            await client.app.state.bus.publish("*", "ping", {"n": 1})
            await asyncio.sleep(0.05)

    pub = asyncio.create_task(publish_until_cancelled())
    try:
        status, events = await read_sse(client.app, "/api/events", stop_events={"ping"}, timeout=10.0, headers=AUTH)
    finally:
        pub.cancel()
        await asyncio.gather(pub, return_exceptions=True)
    assert status == 200
    # Other global events (e.g. engine.status) may legitimately come first.
    assert "ping" in [name for name, _ in events]


async def test_engine_requests_carry_engine_token(monkeypatch):
    import httpx

    from app.config import EngineConfig
    from app.services.engines import EngineManager
    from app.services.events import EventBus

    seen: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("authorization"))
        return httpx.Response(200, json={})

    monkeypatch.setenv("ENGINE_TOKEN", "eng-tok")
    mgr = EngineManager(
        EventBus(),
        [EngineConfig(id="kokoro", display_name="K", url="http://127.0.0.1:8101")],
        transport=httpx.MockTransport(handler),
    )
    await mgr._client.get("http://127.0.0.1:8101/info")
    assert seen == ["Bearer eng-tok"]
    await mgr._client.aclose()


async def test_extra_allowed_host_from_env(client, monkeypatch):
    # The desktop's scheme handler sends `Host: kotoba` over the unix socket.
    assert (await client.get("/api/health", headers={"Host": "kotoba"})).status_code == 421
    monkeypatch.setenv("KOTOBA_ALLOWED_HOSTS", "kotoba, other.local")
    for host in ("kotoba", "KOTOBA", "other.local"):
        assert (await client.get("/api/health", headers={"Host": host})).status_code == 200, host
    assert (await client.get("/api/health", headers={"Host": "evil.com"})).status_code == 421


async def test_extra_allowed_host_keeps_origin_and_token_checks(client, monkeypatch):
    monkeypatch.setenv("KOTOBA_ALLOWED_HOSTS", "kotoba")
    monkeypatch.setenv("KOTOBA_API_TOKEN", TOKEN)
    assert (await client.get("/api/docs", headers={"Host": "kotoba"})).status_code == 401
    assert (await client.get("/api/docs", headers={"Host": "kotoba", **AUTH})).status_code == 200
    r = await client.get("/api/docs", headers={"Host": "kotoba", "Origin": "http://evil.com", **AUTH})
    assert r.status_code == 403


async def test_engine_manager_uses_uds_transport_when_engine_uds_set(monkeypatch):
    import httpx

    from app.config import EngineConfig
    from app.services.engines import EngineManager
    from app.services.events import EventBus

    monkeypatch.setenv("ENGINE_UDS", "/tmp/kotoba-test-engine.sock")
    cfg = [EngineConfig(id="kokoro", display_name="K", url="http://kotoba")]
    mgr = EngineManager(EventBus(), cfg)
    pool = mgr._client._transport._pool
    assert pool._uds == "/tmp/kotoba-test-engine.sock"
    await mgr._client.aclose()

    monkeypatch.delenv("ENGINE_UDS")
    mgr = EngineManager(EventBus(), cfg)
    assert mgr._client._transport._pool._uds is None
    await mgr._client.aclose()


# -- per-replica unix sockets (desktop parallel prepare) ---------------------


def test_engine_uds_env_sizes_pool_and_maps_sockets_one_to_one(monkeypatch):
    from app.config import load_engine_configs

    monkeypatch.setenv("ENGINE_URL_KOKORO", "http://kotoba")
    monkeypatch.setenv("ENGINE_UDS_KOKORO", "/r/engine.sock, /r/engine-2.sock,/r/engine-3.sock")
    kokoro = next(c for c in load_engine_configs() if c.id == "kokoro")
    assert kokoro.uds_paths == ["/r/engine.sock", "/r/engine-2.sock", "/r/engine-3.sock"]
    assert [kokoro.url, *kokoro.replica_urls] == ["http://kotoba"] * 3

    monkeypatch.delenv("ENGINE_UDS_KOKORO")
    kokoro = next(c for c in load_engine_configs() if c.id == "kokoro")
    assert kokoro.uds_paths == []


async def test_each_pool_instance_uses_its_own_socket_transport(monkeypatch):
    from app.config import EngineConfig
    from app.services.engines import EngineManager
    from app.services.events import EventBus

    monkeypatch.setenv("ENGINE_UDS", "/tmp/kotoba-test-engine.sock")
    cfg = EngineConfig(
        id="kokoro", display_name="K", url="http://kotoba", replica_urls=["http://kotoba"],
        uds_paths=["/tmp/kotoba-test-engine.sock", "/tmp/kotoba-test-engine-2.sock"],
    )
    mgr = EngineManager(EventBus(), [cfg])
    try:
        pool = mgr._pool(cfg)
        assert [i.instance_id for i in pool] == ["kokoro", "kokoro#1"]
        c0, c1 = mgr._http(pool[0]), mgr._http(pool[1])
        assert c0 is not c1
        assert c0._transport._pool._uds == "/tmp/kotoba-test-engine.sock"
        assert c1._transport._pool._uds == "/tmp/kotoba-test-engine-2.sock"
        assert mgr._http(pool[1]) is c1  # cached per socket
    finally:
        await mgr.stop()
