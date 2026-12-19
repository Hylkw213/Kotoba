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
    monkeypatch.setenv("KOTOBA_ENGINES", "kokoro")  # Windows
    assert [(c.id, r) for c, r in unavailable_engines()] == [
        ("kitten", "not_offered"), ("zonos", "not_offered"), ("voxcpm", "not_offered"),
    ]


async def test_an_unavailable_model_is_listed_but_cant_be_turned_on(client, tmp_path, monkeypatch):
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
    assert (await client.get("/api/engines/processes")).json() == {"engines": ["kokoro"]}


async def test_models_list_turn_on_and_off(client, tmp_path, monkeypatch):
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf"))
    kokoro = FakeEngine("kokoro", "http://kokoro:1", initially_loaded=True, device="cpu")
    kitten = FakeEngine("kitten", "http://kitten:1", device="cpu")
    _swap(client, [kokoro, kitten], _configs(tmp_path))

    r = await client.get("/api/models")
    assert r.status_code == 200
    by_id = {m["id"]: m for m in r.json()}
    assert by_id["kokoro"]["enabled"] and not by_id["kokoro"]["optional"]
    assert by_id["kitten"]["state"] == "off" and not by_id["kitten"]["downloaded"]
    assert by_id["kitten"]["download_mb"] == 300 and by_id["kitten"]["speed_x"] == 4
    assert by_id["kitten"]["languages"] == ["en-US", "nl"]  # from the catalog while off

    r = await client.get("/api/engines/processes")
    assert r.json() == {"engines": ["kokoro"]}

    r = await client.put("/api/models/kitten", json={"enabled": True})
    assert r.status_code == 200
    assert (await client.get("/api/engines/processes")).json() == {"engines": ["kokoro", "kitten"]}
    # Turning it on loads (= downloads) it in the background.
    for _ in range(50):
        if kitten.load_calls:
            break
        await asyncio.sleep(0.05)
    assert kitten.load_calls == 1

    r = await client.put("/api/models/kitten", json={"enabled": False})
    assert {m["id"]: m for m in r.json()}["kitten"]["state"] == "off"
    assert (await client.get("/api/engines/processes")).json() == {"engines": ["kokoro"]}


async def test_packages_the_models_need_show_up_as_part_of_the_download(client, tmp_path, monkeypatch):
    """On a CPU the desktop app installs PyTorch & co when a model is turned
    on (ADR 43)."""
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


async def test_kokoro_cant_be_turned_off_and_unknown_is_404(client, tmp_path):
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


async def test_quick_clicks_on_several_models_all_stick(client, tmp_path, monkeypatch):
    """Turning models on reads, changes and writes one list: requests that
    overlap must not undo each other."""
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf"))
    configs = _configs(tmp_path) + [
        EngineConfig(id="zonos", display_name="Zonos 3", url="http://zonos:1", coresident=True, optional=True),
    ]
    _swap(client, [FakeEngine(c.id, c.url) for c in configs], configs)
    rs = await asyncio.gather(*(client.put(f"/api/models/{i}", json={"enabled": True}) for i in ("kitten", "zonos")))
    assert all(r.status_code == 200 for r in rs)
    assert (await client.get("/api/engines/processes")).json() == {"engines": ["kokoro", "kitten", "zonos"]}


async def test_kokoro_counts_as_downloaded(client, tmp_path):
    _swap(client, [FakeEngine("kokoro", "http://kokoro:1", device="cpu")], _configs(tmp_path)[:1])
    (kokoro,) = (await client.get("/api/models")).json()
    assert kokoro["downloaded"] and kokoro["state"] == "ready"


def test_engine_speed_counts_requests_in_parallel(tmp_path):
    speed = EngineSpeed(tmp_path)
    for _ in range(4):
        speed.record("kokoro:gpu", 20.0, 5.0, parallel=6)  # 4x each, six at once
    assert abs(speed.measured("kokoro:gpu") - 24.0) < 1e-9


async def test_turning_on_waits_for_an_engine_that_starts_late(client, tmp_path, monkeypatch):
    """The desktop starts (or restarts) the engine a few seconds after the
    model is turned on: the load must still happen once it answers, not be
    given up on the first refused connection."""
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
