"""Voice models (ADR 0038): `GET/PUT /api/models`, removing a download,
`GET /api/engines/processes`, the catalog's per-machine filtering and the
measured-speed bookkeeping. Engines are `FakeEngine`s."""

from __future__ import annotations

import asyncio

from app.config import EngineConfig, WeightsRef, load_engine_configs, unavailable_engines
from app.services import voice_models
from app.services.engine_speed import MIN_AUDIO_S, EngineSpeed
from tests.fake_engine import FakeEngine, make_transport


def _swap(client, engines: list[FakeEngine], configs: list[EngineConfig]) -> None:
    mgr = client.app.state.engines
    if mgr._poll_task is not None:
        mgr._poll_task.cancel()
        mgr._poll_task = None
    mgr._client = mgr._client.__class__(timeout=mgr._client.timeout, transport=make_transport(engines))
    mgr.configs = {c.id: c for c in configs}
    mgr._cache = {}
    client.app.state.models.unavailable = []  # the test's catalog is `configs` alone


def _configs(tmp_path):
    return [
        EngineConfig(id="kokoro", display_name="Kokoro", url="http://kokoro:1", coresident=True,
                     speed={"cpu": 5, "gpu": 30}, download_mb={"cpu": 330}),
        EngineConfig(id="kitten", display_name="Kitten TTS", url="http://kitten:1", coresident=True, optional=True,
                     languages=["en-US", "nl"], speed={"cpu": 4}, download_mb={"cpu": 300},
                     weights=[WeightsRef(repo="KittenML/kitten-tts-2-mini", revision="abc")]),
    ]


def test_unavailable_models_come_with_the_reason(monkeypatch):
    """One rule for every model: what the desktop app can't start here is
    not_offered, a gpu_only one without a GPU needs_gpu. Kokoro (not
    optional) is never listed as unavailable."""
    monkeypatch.delenv("KOTOBA_ENGINES", raising=False)
    monkeypatch.setenv("KOTOBA_DEVICE", "gpu")
    assert unavailable_engines() == []
    monkeypatch.setenv("KOTOBA_DEVICE", "cpu")
    assert [(c.id, r) for c, r in unavailable_engines()] == [("voxcpm", "needs_gpu")]
    monkeypatch.setenv("KOTOBA_CARD_LATER", "1")
    assert [(c.id, r) for c, r in unavailable_engines()] == [("voxcpm", "card_later")]
    monkeypatch.setenv("KOTOBA_ENGINES", "kokoro")  # Windows
    assert [(c.id, r) for c, r in unavailable_engines()] == [
        ("kitten", "not_offered"), ("zonos", "not_offered"), ("voxcpm", "not_offered"),
    ]


async def test_an_unavailable_model_is_listed_but_cant_be_downloaded(client, tmp_path, monkeypatch):
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf"))
    kokoro = FakeEngine("kokoro", "http://kokoro:1", initially_loaded=True, device="cpu")
    _swap(client, [kokoro], _configs(tmp_path)[:1])
    vox = EngineConfig(id="voxcpm", display_name="VoxCPM2", url="http://voxcpm:1", optional=True, gpu_only=True,
                       languages=["en-US", "nl"])
    client.app.state.models.unavailable = [(vox, "needs_gpu")]

    by_id = {m["id"]: m for m in (await client.get("/api/models")).json()}
    assert by_id["voxcpm"]["state"] == "unavailable" and by_id["voxcpm"]["unavailable"] == "needs_gpu"
    assert not by_id["voxcpm"]["enabled"] and by_id["voxcpm"]["languages"] == ["en-US", "nl"]
    assert by_id["kokoro"]["unavailable"] is None
    r = await client.put("/api/models/voxcpm", json={"enabled": True})
    assert r.status_code == 409
    assert await _processes(client) == ["kokoro"]


async def _until(cond, tries=60, pause=0.05):
    for _ in range(tries):
        if cond():
            return
        await asyncio.sleep(pause)
    assert cond()


async def _processes(client):
    return (await client.get("/api/engines/processes")).json()["engines"]


async def test_download_runs_the_engine_until_done_then_it_stops_when_idle(client, tmp_path, monkeypatch):
    """No on/off (#340): downloading starts the engine; once the model is
    there and nothing has used it for the idle time, it stops."""
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf"))
    monkeypatch.setenv("KOTOBA_ENGINE_IDLE_S", "0.5")
    kokoro = FakeEngine("kokoro", "http://kokoro:1", initially_loaded=True, device="cpu")
    kitten = FakeEngine("kitten", "http://kitten:1", device="cpu")
    _swap(client, [kokoro, kitten], _configs(tmp_path))

    by_id = {m["id"]: m for m in (await client.get("/api/models")).json()}
    assert by_id["kokoro"]["enabled"] and not by_id["kokoro"]["optional"]
    assert by_id["kitten"]["state"] == "off" and not by_id["kitten"]["downloaded"]
    assert by_id["kitten"]["download_mb"] == 300 and by_id["kitten"]["speed_x"] == 4
    assert by_id["kitten"]["languages"] == ["en-US", "nl"]  # from the catalog
    assert await _processes(client) == ["kokoro"]

    r = await client.put("/api/models/kitten", json={"enabled": True})
    assert r.status_code == 200
    assert await _processes(client) == ["kokoro", "kitten"]
    await _until(lambda: kitten.load_calls == 1)
    row = {m["id"]: m for m in (await client.get("/api/models")).json()}["kitten"]
    assert row["downloaded"] and row["enabled"] and row["state"] == "ready" and row["loaded"]

    await asyncio.sleep(0.7)
    assert await _processes(client) == ["kokoro"]
    row = {m["id"]: m for m in (await client.get("/api/models")).json()}["kitten"]
    assert row["downloaded"] and row["state"] == "ready" and not row["running"] and not row["loaded"]


async def test_something_that_needs_a_stopped_model_waits_for_its_engine(client, tmp_path, monkeypatch):
    """A sample (or a book being prepared) on a downloaded model whose
    engine isn't running asks for it and waits, instead of failing; the
    model keeps showing its voices meanwhile."""
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf"))
    monkeypatch.setenv("KOTOBA_ENGINE_IDLE_S", "0.5")
    kokoro = FakeEngine("kokoro", "http://kokoro:1", initially_loaded=True, device="cpu")
    kitten = FakeEngine("kitten", "http://kitten:1", device="cpu")
    _swap(client, [kokoro, kitten], _configs(tmp_path))
    mgr, models = client.app.state.engines, client.app.state.models
    monkeypatch.setattr(voice_models, "is_downloaded", lambda cfg: True)
    voices = [v["id"] for v in (await mgr.fresh_status("kitten"))["voices"]]  # it ran once
    assert voices
    kitten.set_unreachable(True)  # stopped
    await models.running_ids()
    assert "kitten" in mgr.parked
    status = await mgr.fresh_status("kitten")
    assert status["availability"] == "idle" and [v["id"] for v in status["voices"]] == voices
    assert {m["id"]: m for m in await models.describe()}["kitten"]["state"] == "ready"

    async def start_later():
        await _until(lambda: "kitten" not in mgr.parked, tries=100)
        assert "kitten" in await _processes(client)
        assert {m["id"]: m for m in await models.describe()}["kitten"]["state"] == "starting"
        kitten.set_unreachable(False)  # the desktop started it

    starter = asyncio.create_task(start_later())
    await asyncio.wait_for(mgr.acquire("kitten"), 10)
    await starter
    assert kitten.load_calls == 1


async def test_remove_is_refused_while_the_model_is_in_use(client, tmp_path, monkeypatch):
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf"))
    kokoro = FakeEngine("kokoro", "http://kokoro:1", initially_loaded=True, device="cpu")
    kitten = FakeEngine("kitten", "http://kitten:1", device="cpu")
    _swap(client, [kokoro, kitten], _configs(tmp_path))
    client.app.state.engines.note_activity("kitten")  # it just made audio
    r = await client.delete("/api/models/kitten/download")
    assert r.status_code == 409 and "in use" in r.json()["detail"]
    monkeypatch.setattr(voice_models, "IN_USE_S", 0.0)
    assert (await client.delete("/api/models/kitten/download")).status_code == 200


async def test_packages_the_models_need_show_up_as_part_of_the_download(client, tmp_path, monkeypatch):
    """On a CPU the desktop app installs PyTorch & co the first time a model
    is needed (ADR 43)."""
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf"))
    kokoro = FakeEngine("kokoro", "http://kokoro:1", initially_loaded=True, device="cpu")
    kitten = FakeEngine("kitten", "http://kitten:1", device="cpu")
    _swap(client, [kokoro], _configs(tmp_path))  # kitten's process isn't there yet

    async def model(engine_id):
        return {m["id"]: m for m in (await client.get("/api/models")).json()}[engine_id]

    async def packages(**body):
        assert (await client.put("/api/engines/packages", json=body)).status_code == 204

    await packages(download_mb=380)
    assert (await model("kitten"))["download_mb"] == 680 and (await model("kitten"))["state"] == "off"
    assert (await model("kokoro"))["download_mb"] == 330 and (await model("kokoro"))["state"] == "ready"

    await client.put("/api/models/kitten", json={"enabled": True})
    await packages(download_mb=380, pct=42.5)
    row = await model("kitten")
    assert row["state"] == "downloading" and row["progress"] == {"stage": "installing", "pct": 42.5}

    await packages(download_mb=380, error="no room")
    row = await model("kitten")
    assert row["state"] == "error" and row["error"] == "no room"
    await client.put("/api/models/kitten", json={"enabled": True})  # "Try again"
    assert (await model("kitten"))["state"] == "starting"

    # Installed: the engine starts and is loaded.
    mgr = client.app.state.engines
    mgr._client = mgr._client.__class__(timeout=mgr._client.timeout, transport=make_transport([kokoro, kitten]))
    await packages(download_mb=0)
    for _ in range(60):
        if kitten.load_calls:
            break
        await asyncio.sleep(0.05)
    assert kitten.load_calls == 1
    assert (await model("kitten"))["download_mb"] == 300
    assert (await client.put("/api/engines/packages", json={"download_mb": -1})).status_code == 422


async def test_kokoro_is_always_there_and_unknown_is_404(client, tmp_path):
    _swap(client, [FakeEngine("kokoro", "http://kokoro:1")], _configs(tmp_path))
    assert (await client.put("/api/models/kokoro", json={"enabled": False})).status_code == 409
    assert (await client.put("/api/models/nope", json={"enabled": True})).status_code == 404
    assert (await client.delete("/api/models/kokoro/download")).status_code == 409


async def test_downloaded_needs_the_complete_marker_and_remove_deletes_it(client, tmp_path, monkeypatch):
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf"))
    _swap(client, [FakeEngine("kokoro", "http://kokoro:1")], _configs(tmp_path))
    repo = tmp_path / "hf" / "hub" / "models--KittenML--kitten-tts-2-mini"
    snap = repo / "snapshots" / "abc"
    snap.mkdir(parents=True)
    (repo / "blobs").mkdir()
    (repo / "blobs" / "x").write_bytes(b"0" * 2_000_000)
    cfg = client.app.state.engines.configs["kitten"]
    assert not voice_models.is_downloaded(cfg)  # started, not finished
    (snap / ".kotoba-complete-0123456789").touch()
    assert voice_models.is_downloaded(cfg)
    by_id = {m["id"]: m for m in (await client.get("/api/models")).json()}
    assert by_id["kitten"]["downloaded"] and by_id["kitten"]["on_disk_mb"] == 2

    r = await client.delete("/api/models/kitten/download")
    assert r.status_code == 200
    assert not repo.exists()


def test_catalog_follows_the_installation(monkeypatch):
    monkeypatch.delenv("KOTOBA_ENGINES", raising=False)
    monkeypatch.setenv("KOTOBA_DEVICE", "gpu")
    assert [c.id for c in load_engine_configs()] == ["kokoro", "kitten", "zonos", "voxcpm"]
    monkeypatch.setenv("KOTOBA_DEVICE", "cpu")
    assert "voxcpm" not in [c.id for c in load_engine_configs()]  # GPU only
    monkeypatch.setenv("KOTOBA_DEVICE", "gpu")
    monkeypatch.setenv("KOTOBA_ENGINES", "kokoro,zonos")
    assert [c.id for c in load_engine_configs()] == ["kokoro", "zonos"]


def test_engine_speed_learns_and_persists(tmp_path):
    speed = EngineSpeed(tmp_path)
    speed.record("kitten:cpu", 20.0, 5.0)
    assert speed.measured("kitten:cpu") is None  # not enough audio yet
    for _ in range(int(MIN_AUDIO_S / 20)):
        speed.record("kitten:cpu", 20.0, 10.0)
    x = speed.measured("kitten:cpu")
    assert x is not None and 2.0 < x < 4.0
    speed.save()
    again = EngineSpeed(tmp_path)
    assert again.measured("kitten:cpu") == x


async def test_downloading_several_models_at_once_runs_them_all(client, tmp_path, monkeypatch):
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf"))
    configs = _configs(tmp_path) + [
        EngineConfig(id="zonos", display_name="Zonos 3", url="http://zonos:1", coresident=True, optional=True),
    ]
    _swap(client, [FakeEngine(c.id, c.url) for c in configs], configs)
    rs = await asyncio.gather(*(client.put(f"/api/models/{i}", json={"enabled": True}) for i in ("kitten", "zonos")))
    assert all(r.status_code == 200 for r in rs)
    assert await _processes(client) == ["kokoro", "kitten", "zonos"]


async def test_kokoro_counts_as_downloaded(client, tmp_path):
    _swap(client, [FakeEngine("kokoro", "http://kokoro:1", device="cpu")], _configs(tmp_path)[:1])
    (kokoro,) = (await client.get("/api/models")).json()
    assert kokoro["downloaded"] and kokoro["state"] == "ready"


def test_engine_speed_counts_requests_in_parallel(tmp_path):
    speed = EngineSpeed(tmp_path)
    for _ in range(4):
        speed.record("kokoro:gpu", 20.0, 5.0, parallel=6)  # 4x each, six at once
    assert abs(speed.measured("kokoro:gpu") - 24.0) < 1e-9


async def test_a_download_waits_for_an_engine_that_starts_late(client, tmp_path, monkeypatch):
    """The desktop starts the engine a few seconds after the download is
    asked for: the load must still happen once it answers, not be given up
    on the first refused connection."""
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf"))
    kokoro = FakeEngine("kokoro", "http://kokoro:1", initially_loaded=True)
    kitten = FakeEngine("kitten", "http://kitten:1")
    kitten.set_unreachable(True)
    _swap(client, [kokoro, kitten], _configs(tmp_path))
    assert (await client.put("/api/models/kitten", json={"enabled": True})).status_code == 200
    await asyncio.sleep(2.5)
    assert kitten.load_calls == 0
    kitten.set_unreachable(False)
    for _ in range(60):
        if kitten.load_calls:
            break
        await asyncio.sleep(0.1)
    assert kitten.load_calls == 1


def test_remove_repo_frees_shared_blobs_no_other_model_uses(tmp_path, monkeypatch):
    """huggingface_hub >= 2.6 keeps file contents once, in <hub>/blobs/xx/,
    and a model's own blobs/ only links there."""
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf"))
    hub = tmp_path / "hf" / "hub"
    store = hub / "blobs" / "3e"
    store.mkdir(parents=True)
    big, common = store / ("3e" + "a" * 62), store / ("3e" + "b" * 62)
    big.write_bytes(b"x" * 1000)
    common.write_bytes(b"y" * 10)
    (store / (big.name + ".refs")).write_text("models--Z--zonos/blobs/e1\n")
    for repo, links in {"models--Z--zonos": {"e1": big, "e2": common}, "models--K--kitten": {"e3": common}}.items():
        blobs = hub / repo / "blobs"
        blobs.mkdir(parents=True)
        for name, target in links.items():
            (blobs / name).symlink_to(target)
    voice_models.remove_repo("Z/zonos")
    assert not (hub / "models--Z--zonos").exists()
    assert not big.exists() and not (store / (big.name + ".refs")).exists()
    assert common.exists()  # Kitten still links to it
    voice_models.remove_repo("K/kitten")
    assert not common.exists()
