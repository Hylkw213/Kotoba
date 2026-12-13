import os
from pathlib import Path

from app.services.host_load import HostLoad


def _proc(root: Path, pid: int, ppid: int, name: str, ticks: int, gpu_ns: int | None = None, client: str = "1"):
    d = root / str(pid)
    (d / "fd").mkdir(parents=True, exist_ok=True)
    (d / "fdinfo").mkdir(exist_ok=True)
    (d / "stat").write_text(f"{pid} ({name}) S {ppid} 0 0 0 0 0 0 0 0 0 {ticks} 0 0 0\n")
    if gpu_ns is not None:
        link = d / "fd" / "5"
        if not link.is_symlink():
            os.symlink("/dev/dri/renderD128", link)
        (d / "fdinfo" / "5").write_text(
            f"pos:\t0\ndrm-driver:\tamdgpu\ndrm-client-id:\t{client}\n"
            f"drm-engine-gfx:\t{gpu_ns} ns\ndrm-engine-compute:\t0 ns\n"
        )


def test_counts_other_programs_gpu_and_cpu_but_not_kotobas_own(tmp_path):
    root = tmp_path
    (root / "self").mkdir()
    (root / "self" / "stat").write_text("")
    hz = os.sysconf("SC_CLK_TCK")
    clock = {"t": 0.0}
    _proc(root, 100, 1, "electron", 0)
    _proc(root, 101, 100, "python", 0, gpu_ns=0, client="7")  # a Kotoba engine
    _proc(root, 200, 1, "eu4", 0, gpu_ns=0, client="9")
    load = HostLoad(proc=str(root), root_pid=100, clock=lambda: clock["t"])
    assert load.sample() is None  # baseline only

    clock["t"] = 10.0
    _proc(root, 101, 100, "python", 80 * hz, gpu_ns=9_000_000_000, client="7")
    _proc(root, 200, 1, "eu4", 15 * hz, gpu_ns=800_000_000, client="9")
    got = load.sample()
    assert got is not None
    assert abs(got.gpu_share - 0.08) < 1e-9
    assert abs(got.cpu_cores - 1.5) < 1e-9
    assert got.top == "eu4"


def test_unavailable_without_proc(tmp_path):
    assert HostLoad(proc=str(tmp_path / "nope"), root_pid=1).sample() is None
