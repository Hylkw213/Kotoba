#!/usr/bin/env python3
"""Writes apps/mobile/assets/firefox_models.json: the newest released Firefox
translation model of every language, with each file's size and SHA-256."""
import json
import re
import urllib.request
from collections import defaultdict
from pathlib import Path

URL = "https://firefox.settings.services.mozilla.com/v1/buckets/main/collections/translations-models/records"
OUT = Path(__file__).resolve().parent.parent / "apps/mobile/assets/firefox_models.json"


def version(text: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", text))


found: dict = defaultdict(lambda: defaultdict(dict))
with urllib.request.urlopen(URL, timeout=60) as answer:
    for r in json.load(answer)["data"]:
        # Not the test versions, nor those Firefox doesn't give to phones.
        if "a" in r["version"] or "!= 'Android'" in r.get("filter_expression", ""):
            continue
        found[f"{r['fromLang']}>{r['toLang']}"][r["version"]][r["fileType"]] = r

lines = []
for pair, versions in sorted(found.items()):
    for v in sorted(versions, key=version, reverse=True):
        files = versions[v]
        if {"model", "lex"} <= set(files) and ("vocab" in files or {"srcvocab", "trgvocab"} <= set(files)):
            row = {
                kind: [r["name"], (a := r["attachment"])["size"], a["hash"], a["location"].split("/")[-1]]
                for kind, r in sorted(files.items())
            }
            lines.append(f"{json.dumps(pair)}:{json.dumps(row, separators=(',', ':'))}")
            break
OUT.write_text("{\n" + ",\n".join(lines) + "\n}\n")
print(f"{len(lines)} models in {OUT}")
