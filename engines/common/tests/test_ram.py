"""`common.ram`: an engine's private RAM for `/health` (#247).

    uv run --python 3.12 --with pytest pytest engines/common/tests/test_ram.py
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from common import ram  # noqa: E402

ROLLUP = """55a0c0000000-7ffd2f1fe000 ---p 00000000 00:00 0                      [rollup]
Rss:             2508800 kB
Pss:             1814528 kB
Shared_Clean:     972800 kB
Shared_Dirty:          0 kB
Private_Clean:     51200 kB
Private_Dirty:   1484800 kB
Referenced:      2400000 kB
Swap:                  0 kB
"""


def test_private_clean_plus_dirty(tmp_path):
    f = tmp_path / "smaps_rollup"
    f.write_text(ROLLUP)
    assert ram.ram_private_mb(str(f)) == 1500.0


def test_unreadable_or_odd_is_none(tmp_path):
    assert ram.ram_private_mb(str(tmp_path / "missing")) is None
    f = tmp_path / "smaps_rollup"
    f.write_text("Rss: 1 kB\n")
    assert ram.ram_private_mb(str(f)) is None


def test_this_process_on_linux():
    if not os.path.exists("/proc/self/smaps_rollup"):
        return
    mb = ram.ram_private_mb()
    assert mb is not None and mb > 1
