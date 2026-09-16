"""`VramReader` — whole-GPU VRAM usage from host sysfs, for the VRAM
governor in `app/services/engines.py::EngineManager` (see that module's
docstring for the governor's admission/shedding policy).

Reads `/sys/class/drm/card*/device/mem_info_vram_{used,total}` — AMDGPU
(ROCm) exposes these for the WHOLE card, not just what any one process
allocated, which is exactly what the governor needs: it has to see VRAM
used by the desktop compositor, games, and any other process sharing the
card, not just this app's own engine containers. Verified (2026-09-15):
even a plain, non-privileged `docker run` container can read these files
without any extra bind mount or `--privileged` — Docker's default sysfs
exposure is enough — so `docker-compose.yml`'s `api` service needs no
special volume/device entry for this (see the "VRAM budget" section of
README.md).

Card selection: an explicit `card` (or the `GPU_SYSFS_CARD` env var, e.g.
`"card1"`) pins one card; otherwise the first `/sys/class/drm/card*`
directory whose `device/mem_info_vram_total` file exists and is readable
wins (a card lacking that file — e.g. an integrated GPU sharing the box
with a discrete AMD one — is skipped). If nothing readable turns up at
all (no such sysfs path — not on Linux, no GPU, or a permissions/bind-mount
problem), `read()` returns `None` and `EngineManager` disables the whole
governor with a single logged warning (never on every 3s tick) rather than
raising.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

DRM_ROOT = Path("/sys/class/drm")


@dataclass(frozen=True)
class VramUsage:
    used_mb: float
    total_mb: float


class VramReader:
    def __init__(self, card: str | None = None, drm_root: Path = DRM_ROOT) -> None:
        """`card` overrides `GPU_SYSFS_CARD`/auto-detection when given
        explicitly (mainly for tests); `drm_root` is overridable too, so
        tests can point this at a fabricated directory tree instead of the
        real `/sys/class/drm` — no monkeypatching of module-level state
        needed."""
        self._card = card or os.environ.get("GPU_SYSFS_CARD") or None
        self._drm_root = drm_root
        self._resolved_card: str | None = None
        self._warned = False

    def _candidate_cards(self) -> list[str]:
        if self._card:
            return [self._card]
        if not self._drm_root.is_dir():
            return []
        try:
            return sorted(p.name for p in self._drm_root.iterdir() if p.name.startswith("card") and p.is_dir())
        except OSError:
            return []

    def _find_card(self) -> str | None:
        if self._resolved_card is not None:
            return self._resolved_card
        for name in self._candidate_cards():
            total_path = self._drm_root / name / "device" / "mem_info_vram_total"
            if total_path.exists():
                self._resolved_card = name
                return name
        return None

    def read(self) -> VramUsage | None:
        """Returns the card's current (used_mb, total_mb), or `None` if
        the governor should be disabled (see the module docstring). Safe
        to call every governor tick — cheap sysfs reads, no subprocess."""
        card = self._find_card()
        if card is None:
            if not self._warned:
                logger.warning(
                    "GPU sysfs VRAM info not found under %s (looked for %s) "
                    "-- VRAM governor disabled",
                    self._drm_root,
                    f"card={self._card!r}" if self._card else "any card with mem_info_vram_total",
                )
                self._warned = True
            return None
        base = self._drm_root / card / "device"
        try:
            used_bytes = int((base / "mem_info_vram_used").read_text().strip())
            total_bytes = int((base / "mem_info_vram_total").read_text().strip())
        except (OSError, ValueError) as exc:
            if not self._warned:
                logger.warning(
                    "could not read VRAM sysfs files under %s: %s -- VRAM governor disabled", base, exc
                )
                self._warned = True
            return None
        return VramUsage(used_mb=used_bytes / (1024 * 1024), total_mb=total_bytes / (1024 * 1024))

    @property
    def card(self) -> str | None:
        """The resolved card name (e.g. `"card1"`), or `None` if none has
        been found yet/ever. Mainly for logging/diagnostics."""
        return self._find_card()
