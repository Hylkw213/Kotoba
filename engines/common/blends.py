"""The user's blends: named, immutable weighted sums of 2-4 of an engine's own
voices, in `<directory>/blends.json`. Only the recipe is stored; the engine
computes the blended voice when it needs it. The api's backup reads and writes
this file too (apps/api/app/services/own_voices.py).

Shared by the engines whose voices are style vectors (Kokoro, Kitten).
Imports no model library, so it is unit testable.
"""

from __future__ import annotations

import json
import logging
import math
import os
import secrets
import threading
from pathlib import Path
from typing import Callable

from common.backend import VoiceManagementError
from common.schemas import BlendComponent, Voice

logger = logging.getLogger("engine.blends")

BLENDS_FILE = "blends.json"
MAX_TRIES = 4


def is_try(voice_id: str) -> bool:
    """A blend made only to listen to: not worth caching."""
    return "_try_" in voice_id


class BlendStore:
    """`catalog()` gives the engine's own voices by id; `prefix(voice_id)` is
    what a blend's id starts with when that voice weighs most in it."""

    def __init__(
        self, directory: Path, catalog: Callable[[], dict[str, Voice]], prefix: Callable[[str], str]
    ) -> None:
        self.dir = Path(directory)
        self._catalog = catalog
        self._prefix = prefix
        self._lock = threading.RLock()
        self._tries: dict[str, list[BlendComponent]] = {}  # the last few, not saved

    def _read(self) -> list[dict]:
        path = self.dir / BLENDS_FILE
        if not path.exists():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            logger.warning("unreadable %s; treating as empty", path)
            return []

    def _write(self, blends: list[dict]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self.dir / BLENDS_FILE
        tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
        tmp.write_text(json.dumps(blends, indent=2), encoding="utf-8")
        os.replace(tmp, path)

    def rename_unnamed(self) -> None:
        """A blend saved without a name used to be called after its voices
        ("Aoede + Bella + Jessica"), too long for where names are shown. They
        become "Blend 1", "Blend 2", ...; new ones always have a name."""
        with self._lock:
            blends, catalog = self._read(), self._catalog()
            taken = {b.get("name") for b in blends}
            changed = False
            for b in blends:
                names = [catalog[c["voice"]].name for c in b["components"] if c["voice"] in catalog]
                if b["name"] != " + ".join(names)[:60]:
                    continue
                n = 1
                while f"Blend {n}" in taken:
                    n += 1
                b["name"] = f"Blend {n}"
                taken.add(b["name"])
                changed = True
            if changed:
                self._write(blends)

    def _voice(self, b: dict, catalog: dict[str, Voice]) -> Voice:
        comps = [BlendComponent(**c) for c in b["components"]]
        top = max(comps, key=lambda c: c.weight)  # max() keeps the first on ties
        base = catalog[top.voice]
        parts = ", ".join(f"{round(c.weight * 100)}% {catalog[c.voice].name}" for c in comps)
        return Voice(
            id=b["id"],
            name=b["name"],
            gender=base.gender,
            description=f"Blend: {parts}",
            language=base.language,
            language_label=base.language_label,
            installed=True,
            removable=True,
            blend=comps,
            made="blend",
        )

    def list_voices(self) -> list[Voice]:
        """Leaves out a blend of a voice the engine doesn't list (its model
        isn't downloaded yet)."""
        with self._lock:
            catalog = self._catalog()
            return [
                self._voice(b, catalog)
                for b in self._read()
                if all(c["voice"] in catalog for c in b["components"])
            ]

    def components(self, voice_id: str) -> list[BlendComponent] | None:
        """What a blend is made of; None when there is no such blend."""
        with self._lock:
            if voice_id in self._tries:
                return self._tries[voice_id]
            entry = next((b for b in self._read() if b["id"] == voice_id), None)
        return None if entry is None else [BlendComponent(**c) for c in entry["components"]]

    def check(
        self, name: str, components: list[BlendComponent], try_out: bool = False
    ) -> tuple[str, list[BlendComponent]]:
        """The name trimmed and the weights summing to 1, or a 400."""
        name = "Try" if try_out else (name or "").strip()
        if not 1 <= len(name) <= 60:
            raise VoiceManagementError(400, "blend name must be 1-60 characters")
        if not 2 <= len(components) <= 4:
            raise VoiceManagementError(400, "a blend needs 2 to 4 voices")
        ids = [c.voice for c in components]
        if len(set(ids)) != len(ids):
            raise VoiceManagementError(400, "blend voices must be distinct")
        catalog = self._catalog()
        for c in components:
            if c.voice not in catalog:
                raise VoiceManagementError(400, f"unknown or non-preset blend voice {c.voice!r}")
            if not c.weight > 0:
                raise VoiceManagementError(400, "blend weights must be greater than 0")
            if not math.isfinite(c.weight):
                raise VoiceManagementError(400, "blend weights must be finite numbers")
        total = sum(c.weight for c in components)
        # Weights near the float limit sum to infinity, which divides every
        # weight down to 0: a blend of 0% and 0% (#217).
        if not math.isfinite(total):
            raise VoiceManagementError(400, "blend weights are too large")
        return name, [BlendComponent(voice=c.voice, weight=c.weight / total) for c in components]

    def create(self, name: str, components: list[BlendComponent], try_out: bool = False) -> Voice:
        name, norm = self.check(name, components, try_out)
        top = max(norm, key=lambda c: c.weight)
        with self._lock:
            if try_out:
                tid = f"{self._prefix(top.voice)}_try_{secrets.token_hex(4)}"
                self._tries[tid] = norm
                for old in list(self._tries)[:-MAX_TRIES]:
                    del self._tries[old]
                entry = {"id": tid, "name": name, "components": [c.model_dump() for c in norm]}
                return self._voice(entry, self._catalog())
            blends = self._read()
            existing = {b["id"] for b in blends}
            while True:
                bid = f"{self._prefix(top.voice)}_blend_{secrets.token_hex(4)}"
                if bid not in existing:
                    break
            entry = {"id": bid, "name": name, "components": [c.model_dump() for c in norm]}
            self._write([*blends, entry])
            return self._voice(entry, self._catalog())

    def delete(self, voice_id: str) -> bool:
        with self._lock:
            blends = self._read()
            kept = [b for b in blends if b["id"] != voice_id]
            if len(kept) == len(blends):
                return False
            self._write(kept)
            return True
