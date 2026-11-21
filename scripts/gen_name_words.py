"""Regenerate apps/api/app/pronunciation_names.txt: the capitalised words
whose pronunciation the Kokoro names layer (engines/kokoro/names.py) changes
relative to plain misaki. The api uses it to invalidate cached audio only for
chunks that contain such a word (see apps/api/app/services/pronunciation.py).

Run when names.py / cmudict.dict change (and bump PRONUNCIATION_VERSION):
  uv run --python 3.12 --with "misaki==0.9.4" --with num2words --with spacy \\
      python -I scripts/gen_name_words.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "engines" / "kokoro"))
import espeak_cli  # noqa: E402
import names  # noqa: E402

espeak_cli.install()
from misaki import en  # noqa: E402

lex = en.Lexicon(british=False)
out = []
for w in names._load():  # CMUdict is ASCII; non-ASCII names are handled by rule in pronunciation.py (generation 2)
    cap = w.capitalize()
    if len(w) < 2 or w in lex.golds or w in lex.silvers or cap in lex.golds or cap in lex.silvers:
        continue
    new = names.name_phonemes(cap, "NNP", lex.golds, lex.silvers)
    if new is None:
        continue
    new = en.apply_stress(new, 0.5)
    old, _ = lex.get_word(cap, "NNP", 0.5, None)
    if old != new:
        out.append(w)
dest = ROOT / "apps" / "api" / "app" / "pronunciation_names.txt"
dest.write_text("\n".join(sorted(out)) + "\n", encoding="utf-8")
print(len(out), "words ->", dest)
