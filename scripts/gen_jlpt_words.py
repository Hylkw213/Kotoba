"""Regenerate apps/api/app/jlpt_words.txt: which JLPT level (N5 to N1) a
Japanese word is, for language learning (#325).

The levels are Jonathan Waller's (tanos.co.uk, CC BY), as tied to JMdict's
entries by yomitan-jlpt-vocab (CC BY-SA 4.0). JMdict (CC BY-SA 4.0) adds the
other ways a word is written: the list has いる, a text 居る. See
THIRD_PARTY_NOTICES.md.

Download into an empty folder:
  https://www.edrdg.org/pub/Nihongo/JMdict_e.gz
  https://raw.githubusercontent.com/stephenmk/yomitan-jlpt-vocab/<commit>/original_data/n1.csv (to n5.csv)
and run, from the root of the repo:
  uv run --python 3.12 --with lxml python -I scripts/gen_jlpt_words.py <folder>
"""

import csv
import gzip
import sys
from pathlib import Path

from lxml import etree

SOURCE = "yomitan-jlpt-vocab b062d4e"
DEST = Path(__file__).resolve().parent.parent / "apps" / "api" / "app" / "jlpt_words.txt"
# Words the list has twice, in kana and much harder in kanji, as if they were two.
TWICE = {
    "彼の": "あの", "此れ": "これ", "其れ": "それ", "段々": "だんだん", "嗚呼": "ああ",
    "然う": "そう", "若し": "もし", "屡々": "しばしば", "稍": "やや", "事": "こと",
}
# On Waller's lists, but lost or misplaced on the way to the files used here.
EXTRA = {
    ("顔", "かお"): 5, ("父", "ちち"): 5, ("母", "はは"): 5, ("どう", "どう"): 5, ("無い", "ない"): 5,
    ("直ぐ", "すぐ"): 5, ("どんな", "どんな"): 5, ("平仮名", "ひらがな"): 5, ("片仮名", "かたかな"): 5,
    ("失礼", "しつれい"): 4, ("こう", "こう"): 4,
}


def hiragana(text: str) -> str:
    return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in text)


folder = Path(sys.argv[1])
rows = []  # (level, JMdict's number, kana, kanji)
for level in (5, 4, 3, 2, 1):
    with open(folder / f"n{level}.csv", encoding="utf-8", newline="") as f:
        # A few rows are only a character, not an entry.
        rows += [(level, r["jmdict_seq"], r["kana"], r["kanji"]) for r in csv.DictReader(f) if r["jmdict_seq"]]

# Listed twice (それ as N5, 其れ as N1): the easiest counts for both.
easiest: dict[str, int] = {}
for level, seq, *_ in rows:
    easiest.setdefault(seq, level)
rows = [(easiest[seq], seq, kana, kanji) for _, seq, kana, kanji in rows]

spellings: dict[str, list[str]] = {}
with gzip.open(folder / "JMdict_e.gz", "rb") as f:
    for _, entry in etree.iterparse(f, tag="entry", load_dtd=False, no_network=True, resolve_entities=True):
        if (seq := entry.findtext("ent_seq")) in easiest:
            spellings[seq] = [k.findtext("keb") for k in entry.iterfind("k_ele")]
        entry.clear()

in_kana = {kana: level for level, _, kana, kanji in reversed(rows) if not kanji}
for i, (level, seq, kana, kanji) in enumerate(rows):
    if any(TWICE.get(w) == kana for w in spellings.get(seq, [])):
        rows[i] = (max(level, in_kana.get(kana, level)), seq, kana, kanji)

# (written, read) -> level. What the list itself has goes before another
# spelling (会う is N5, its spelling 遭う a word of its own), then the easiest.
found: dict[tuple[str, str], int] = dict(EXTRA)
for level, _, kana, kanji in sorted(rows, key=lambda r: -r[0]):
    found.setdefault((kanji or kana, hiragana(kana)), level)
for level, seq, kana, _ in sorted(rows, key=lambda r: -r[0]):
    for written in spellings.get(seq, []):
        found.setdefault((written, hiragana(kana)), level)

lines = [
    "# JLPT levels, made by scripts/gen_jlpt_words.py: level, how it is written, how it is read (when that differs).",
    f"# From Jonathan Waller's lists (tanos.co.uk, CC BY), {SOURCE} and JMdict (EDRDG). This file: CC BY-SA 4.0.",
]
for (written, kana), level in sorted(found.items(), key=lambda x: (-x[1], x[0])):
    lines.append(f"{level}\t{written}" + (f"\t{kana}" if kana != written else ""))
DEST.write_text("\n".join(lines) + "\n", encoding="utf-8")
print(len(rows), "words,", len(found), "spellings ->", DEST)
