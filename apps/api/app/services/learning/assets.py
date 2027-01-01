"""What language learning downloads: the model that matches two editions,
the translation model, and dictionaries. Like voice models, nothing is
fetched until the user asks for something that needs it, and Settings shows
each one's size and can remove it.

Models come from the Hugging Face hub at a pinned commit, into the same cache
as the voice models. Dictionaries: see `dictionary.py`.
"""

from __future__ import annotations

import asyncio
import os
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.services import voice_models

MARKER = ".kotoba-complete-learning"


@dataclass(frozen=True)
class Model:
    id: str
    name: str
    description: str
    repo: str
    revision: str
    files: tuple[str, ...]
    size_mb: int
    license: str


MATCHER = Model(
    id="matcher",
    name="Edition matcher",
    description="Finds which sentences of two editions belong together, in any pair of 109 languages.",
    repo="Xenova/LaBSE",
    revision="147002d501fc76ecd313c631999ea796520fea74",
    files=("onnx/model_quantized.onnx", "tokenizer.json"),
    size_mb=485,
    license="Apache-2.0",
)
TRANSLATOR = Model(
    id="translator",
    name="Translator",
    description="Translates a book on this computer when you have no edition in a language you read.",
    repo="Nextcloud-AI/madlad400-3b-mt-ct2-int8",
    revision="aa32bbdeba7880eff2096ec044cb155a340a9400",
    files=("model.bin", "config.json", "shared_vocabulary.json", "spiece.model"),
    size_mb=2960,
    license="Apache-2.0",
)
# For audiobooks read by a person (`services/recordings`).
LISTENER = Model(
    id="listener",
    name="Audiobook listener",
    description="Writes down what is said in an audiobook, to find each sentence in it.",
    repo="Systran/faster-whisper-base",
    revision="ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66",
    files=("config.json", "model.bin", "tokenizer.json", "vocabulary.txt"),
    size_mb=145,
    license="MIT",
)
# Half the mistakes of the small one, for three times the work: for a book whose
# text is made from the audio.
WRITER = Model(
    id="writer",
    name="Audiobook writer",
    description="Writes the text of an audiobook that you don't have the ebook of.",
    repo="Systran/faster-whisper-small",
    revision="536b0662742c02347bc0e980a01041f333bce120",
    files=("config.json", "model.bin", "tokenizer.json", "vocabulary.txt"),
    size_mb=486,
    license="MIT",
)
MODELS = {m.id: m for m in (MATCHER, TRANSLATOR, LISTENER, WRITER)}


def folder(model: Model) -> Path:
    return voice_models._repo_dir(model.repo) / "snapshots" / model.revision


def is_downloaded(model: Model) -> bool:
    return (folder(model) / MARKER).exists()


def _bytes_in(path: Path) -> int:
    total = 0
    if path.is_dir():
        for f in path.iterdir():
            try:
                total += f.stat().st_size
            except OSError:
                pass
    return total


def download(model_id: str, report: Callable[..., None]) -> None:
    """In a worker process (`worker.run`): fetches a model, reporting
    `("downloading", percent)`."""
    # The desktop app runs the api offline; this download was asked for. Read
    # when huggingface_hub is imported, which this new process may have done.
    os.environ["HF_HUB_OFFLINE"] = "0"
    from huggingface_hub import constants, snapshot_download

    constants.HF_HUB_OFFLINE = False
    model = MODELS[model_id]
    if is_downloaded(model):
        return
    # The hub's faster transfer writes in bursts and elsewhere; the plain one
    # fills the file we watch.
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
    blobs = voice_models._repo_dir(model.repo) / "blobs"
    done = threading.Event()

    def watch() -> None:
        while not done.wait(1.0):
            report("downloading", min(99.0, 100 * _bytes_in(blobs) / (model.size_mb * 1e6)))

    report("downloading", 0.0)
    threading.Thread(target=watch, daemon=True).start()
    try:
        local = snapshot_download(model.repo, revision=model.revision, allow_patterns=list(model.files))
    finally:
        done.set()
    missing = [f for f in model.files if not (Path(local) / f).exists()]
    if missing:
        raise RuntimeError(f"the download is missing {', '.join(missing)}")
    (Path(local) / MARKER).touch()


async def remove(model: Model) -> None:
    await asyncio.to_thread(voice_models.remove_repo, model.repo)


def describe(model: Model) -> dict[str, Any]:
    return {
        "id": model.id,
        "name": model.name,
        "description": model.description,
        "license": model.license,
        "size_mb": model.size_mb,
        "downloaded": is_downloaded(model),
    }
