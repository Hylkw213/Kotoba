#!/usr/bin/env python3
"""Write packages/textpipe/textpipe/data/english_words.txt, the word list
textpipe uses to tell a word cut at a line end ("pre-" / "dicts") from one
written with a hyphen ("self-" / "aware").

It holds the headwords of the CMU Pronouncing Dictionary that the Kokoro
engine ships. textpipe can't read that file itself: it doesn't depend on
the engines. Run this again when cmudict.dict changes.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "engines/kokoro/data/cmudict.dict"
TARGET = ROOT / "packages/textpipe/textpipe/data/english_words.txt"

# In the dictionary as one word, but normally written with a hyphen.
HYPHENATED = {"multipart"}


def words() -> list[str]:
    entries = (line.split(" ", 1)[0] for line in SOURCE.read_text(encoding="utf-8").splitlines())
    return sorted({w for w in entries if w.isascii() and w.isalpha() and w.islower()} - HYPHENATED)


if __name__ == "__main__":
    TARGET.parent.mkdir(exist_ok=True)
    TARGET.write_text("\n".join(words()) + "\n", encoding="ascii")
    print(f"{TARGET.relative_to(ROOT)}: {len(words())} words")
