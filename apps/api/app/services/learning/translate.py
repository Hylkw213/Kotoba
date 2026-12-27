"""Machine translation of a book, for when there is no edition in a language
the user reads. MADLAD-400 (3B, int8) on CTranslate2: any of its languages
into any other, on this computer.

Clearly worse than a published translation, and labelled so everywhere it
shows. Sentences are done in batches and saved as they come (`cache_path`),
so the reader can use what is there, and stopping loses nothing.
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import time
from collections.abc import Callable
from pathlib import Path

# Sentences the model takes at once, and how many are handed over at a time:
# the translator sorts those by length, so that short sentences don't wait for
# long ones, and shares them out between its workers. Saved and reported per
# batch: a round takes minutes, and a short book is less than one. Batches of
# 24 were no faster than 8 on a CPU, and said how far it is a third as often.
BATCH = 8
ROUND = 12 * BATCH
POLL_S = 0.2
# MADLAD was trained on single sentences; a very long one is cut here.
MAX_TOKENS = 256

# Without it the model doesn't know that the sentence is over and makes up how
# it goes on ("El niño": "The child is in the middle of the room."). This
# conversion's config.json leaves it to us (`add_source_eos` is false).
_END = "</s>"

_LETTER = re.compile(r"[^\W\d_]")


def key(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def cache_path(doc_dir: Path, language: str) -> Path:
    """The number goes up when translations made before are no longer good enough."""
    return doc_dir / f"translation-{language}-2.jsonl"


def tidy(text: str) -> str:
    """The model learnt from web pages too, and now and then writes like one
    ("they don &apos;t talk .")."""
    if "&" not in text or (plain := html.unescape(text)) == text:
        return text
    return re.sub(r" (['’]\w|[.,;:!?])", r"\1", plain)


def load_cache(path: Path) -> dict[str, str]:
    """What has been translated so far, by `key`. A damaged line
    is skipped (and done again)."""
    out: dict[str, str] = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                if "\ufffd" in line:
                    continue
                try:
                    k, text = json.loads(line)
                    out[k] = tidy(text)
                except (ValueError, TypeError):
                    continue
    except OSError:
        pass
    return out


def model_input(pieces: list[str]) -> list[str]:
    return [*pieces[: MAX_TOKENS - 1], _END]


def translate(folder: str, target: str, sentences: list[str], cache_file: str, report: Callable[..., None]) -> int:
    """In a worker process: translates what isn't in the cache yet, in the
    order given, reporting `("translating", done, total)`."""
    import ctranslate2
    import sentencepiece

    path = Path(cache_file)
    have = load_cache(path)
    todo = list(dict.fromkeys(s for s in sentences if key(s) not in have))
    total = len(set(sentences))
    done = total - len(todo)
    report("translating", done, total)
    if not todo:
        return total
    cores = max(1, (os.cpu_count() or 2) // 2)
    # Two workers with half the threads each are faster than one with all.
    workers = 2 if cores >= 4 else 1
    translator = ctranslate2.Translator(
        folder, device="cpu", compute_type="int8", inter_threads=workers, intra_threads=cores // workers
    )
    pieces = sentencepiece.SentencePieceProcessor(str(Path(folder) / "spiece.model"))
    report("translating", done, total)  # the time left counts from here
    with open(path, "a", encoding="utf-8") as out:
        if path.stat().st_size:
            out.write("\n")  # after a line a crash cut off
        for at in range(0, len(todo), ROUND):
            batch = todo[at : at + ROUND]
            spoken = [s for s in batch if _LETTER.search(s)]
            results = translator.translate_batch(
                [model_input(pieces.encode(f"<2{target}> {s}", out_type=str)) for s in spoken],
                beam_size=2,
                repetition_penalty=1.1,
                no_repeat_ngram_size=5,
                max_decoding_length=MAX_TOKENS,
                max_batch_size=BATCH,
                asynchronous=True,
            )
            waiting = dict(zip(spoken, results))
            texts = {s: s for s in batch if s not in waiting}  # "* * *" stays as it is
            while waiting or texts:
                ready = [s for s, r in waiting.items() if r.done()]
                if waiting and not ready:
                    time.sleep(POLL_S)
                    continue
                for s in ready:
                    texts[s] = pieces.decode(waiting.pop(s).result().hypotheses[0]).strip()
                for s, text in texts.items():
                    out.write(json.dumps([key(s), text], ensure_ascii=False) + "\n")
                out.flush()
                done += len(texts)
                texts = {}
                report("translating", done, total)
    return total
