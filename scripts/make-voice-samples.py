#!/usr/bin/env python3
"""Records the voice samples the app ships (ADR 0038): one short clip per
voice of every voice model, so any voice can be heard before its model is
downloaded, plus `index.json`, the list of every model's voices (the app
otherwise only learns them from a running engine).

Each engine runs as its real server (`common.run`, guard and aligner
included) on a loopback port, one at a time; a take the guard marks
degraded is made again with another seed.

    scripts/make-voice-samples.py --python <runtime>/bin/python \\
        [--engines kokoro,kitten,zonos,voxcpm] [--only-missing]

Needs the models downloaded (HF_HOME as the app uses it, default
~/.local/share/kotoba/models/hf), a GPU for voxcpm, and ffmpeg. Writes
apps/web/public/voice-samples/<engine>/<voice>.opus and index.json.
Standard library only, so any python3 can run it.
"""

from __future__ import annotations

import argparse
import base64
import http.client
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "apps/web/public/voice-samples"
def _free_port() -> int:
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# A free port, not a fixed one: another engine on this machine may already
# hold any given port, and /health would then be answered by it.
PORT = _free_port()
WORK = Path(tempfile.mkdtemp(prefix="kotoba-voice-samples-"))

# One hard sentence written for Kotoba, the same in every language: a
# time, a date, a year, a large number, money, and names that are hard in
# that language and foreign ones. It shows how a voice copes with real books
# (the text is normalized for its language first, as the app does).
TEXTS = {
    "en-US": "At 6:45 on March 14, 1879, Dr. Siobhán Nguyen-Okafor sold 2,350 maps of Worcestershire and Llanfairpwllgwyngyll to Mr. Tchaikovsky for $17.50.",
    "en-GB": "At 6:45 on 14 March 1879, Dr. Siobhán Nguyen-Okafor sold 2,350 maps of Worcestershire and Llanfairpwllgwyngyll to Mr. Tchaikovsky for 17 guineas.",
    "nl": "Om 6:45 op 14 maart 1879 verkocht dr. Siobhán Nguyen-Okafor 2.350 kaarten van 's-Hertogenbosch en Scheveningen aan Tsjaikovski voor 17 gulden.",
    "de": "Um 6:45 Uhr am 14. März 1879 verkaufte Dr. Siobhán Nguyen-Okafor 2.350 Karten von Mönchengladbach und Oberammergau an Herrn Tschaikowski für 17 Taler.",
    "fr": "À 6 h 45, le 14 mars 1879, la docteure Siobhán Nguyen-Okafor vendit 2 350 cartes de Saint-Rémy-de-Provence et de Pfaffenheim à M. Tchaïkovski pour 17 louis.",
    "es": "A las 6:45 del 14 de marzo de 1879, la doctora Siobhán Nguyen-Okafor vendió 2.350 mapas de Xochimilco y Sanlúcar de Barrameda a Chaikovski por 17 pesos.",
    "it": "Alle 6:45 del 14 marzo 1879 la dottoressa Siobhán Nguyen-Okafor vendette 2.350 mappe di Bressanone e Sgurgola a Čajkovskij per 17 lire.",
    "pt-BR": "Às 6h45 de 14 de março de 1879, a doutora Siobhán Nguyen-Okafor vendeu 2.350 mapas de Itaquaquecetuba e Pindamonhangaba a Tchaikovsky por 17 réis.",
    "pt": "Às 6h45 de 14 de março de 1879, a doutora Siobhán Nguyen-Okafor vendeu 2350 mapas de Vila Nova de Foz Côa e Sobral de Monte Agraço a Tchaikovsky por 17 réis.",
    "da": "Klokken 6.45 den 14. marts 1879 solgte dr. Siobhán Nguyen-Okafor 2.350 kort over Kværndrup og Rødovre til Tjajkovskij for 17 rigsdaler.",
    "no": "Klokka 6.45 den 14. mars 1879 solgte dr. Siobhán Nguyen-Okafor 2350 kart over Kvæfjord og Bjørnafjorden til Tsjajkovskij for 17 spesidaler.",
    "sv": "Klockan 6.45 den 14 mars 1879 sålde dr Siobhán Nguyen-Okafor 2 350 kartor över Hjo och Kvidinge till Tjajkovskij för 17 riksdaler.",
    "fi": "Kello 6.45 14. maaliskuuta 1879 tohtori Siobhán Nguyen-Okafor myi 2 350 karttaa Hyvinkäästä ja Äänekoskesta Tšaikovskille 17 markalla.",
    "pl": "O 6:45, 14 marca 1879 roku, doktor Siobhán Nguyen-Okafor sprzedała 2350 map Szczebrzeszyna i Bydgoszczy Czajkowskiemu za 17 złotych.",
    "cs": "V 6:45 dne 14. března 1879 prodala doktorka Siobhán Nguyen-Okafor 2 350 map Třeboně a Křtin Čajkovskému za 17 zlatých.",
    "ro": "La ora 6:45, pe 14 martie 1879, doctorița Siobhán Nguyen-Okafor a vândut 2.350 de hărți ale Bistriței și Hârlăului lui Ceaikovski pentru 17 galbeni.",
    "ru": "В 6:45 14 марта 1879 года доктор Шивон Нгуен-Окафор продала 2350 карт Череповца и Петропавловска-Камчатского Чайковскому за 17 рублей.",
    "uk": "О 6:45 14 березня 1879 року лікарка Шивон Нгуєн-Окафор продала 2350 мап Хмельницького та Дніпродзержинська Чайковському за 17 карбованців.",
    "tr": "14 Mart 1879'da saat 6.45'te Doktor Siobhán Nguyen-Okafor, Kahramanmaraş ve Afyonkarahisar'ın 2.350 haritasını Çaykovski'ye 17 liraya sattı.",
    "hi": "14 मार्च 1879 को सुबह 6:45 बजे डॉक्टर सियोभान न्गुयेन-ओकाफ़ोर ने तिरुवनंतपुरम और विशाखापत्तनम के 2,350 नक्शे त्चाइकोव्स्की को 17 रुपये में बेचे।",
    "ko": "1879년 3월 14일 오전 6시 45분, 시오반 응우옌오카포 박사는 의정부와 횡성의 지도 2,350장을 차이콥스키에게 17원에 팔았다.",
    "ja": "1879年3月14日午前6時45分、シボーン・グエン＝オカフォー博士は、我孫子と太秦の地図2350枚をチャイコフスキーに17円で売った。",
    "zh": "1879年3月14日早上6点45分，西沃恩·阮·奥卡福博士把2350张六安和乐清的地图卖给了柴可夫斯基，收了17块银元。",
    "sw": "Saa 6:45 tarehe 14 Machi 1879, Daktari Siobhán Nguyen-Okafor aliuza ramani 2,350 za Kilimanjaro na Ngorongoro kwa Tchaikovsky kwa shilingi 17.",
}
ALIASES = {"en": "en-US", "pt-PT": "pt", "nb": "no"}
ATTEMPTS = 6  # takes per voice (each one already guarded and retried by the engine)


def raw_text_for(language: str | None) -> str:
    lang = ALIASES.get(language or "", language or "en-US")
    if lang in TEXTS:
        return TEXTS[lang]
    base = lang.split("-")[0]
    return TEXTS.get(ALIASES.get(base, base), TEXTS["en-US"])


_normalized: dict[str, str] = {}


def text_for(python: str, language: str | None) -> str:
    """The sentence as the app would send it: normalized by textpipe for
    its language (numbers spelled out in English only)."""
    key = language or ""
    if key not in _normalized:
        code = (
            "import sys, json; from textpipe.normalize import normalize; "
            "print(json.dumps(normalize(sys.argv[1], sys.argv[2] or None).text))"
        )
        out = subprocess.run(
            [python, "-c", code, raw_text_for(language), key],
            env={**os.environ, "PYTHONPATH": str(ROOT / "packages/textpipe")},
            capture_output=True,
            text=True,
            check=True,
        )
        _normalized[key] = json.loads(out.stdout)
    return _normalized[key]


def request(method: str, path: str, body: dict | None = None, timeout: float = 900) -> tuple[int, dict]:
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=timeout)
    c.request(method, path, json.dumps(body) if body is not None else None, {"Content-Type": "application/json"})
    r = c.getresponse()
    data = r.read()
    try:
        return r.status, json.loads(data)
    except ValueError:
        return r.status, {"raw": data[:200].decode(errors="replace")}


def start_engine(python: str, engine: str, log: Path) -> subprocess.Popen:
    src = WORK / "src"
    src.mkdir(exist_ok=True)
    for name, rel in {
        "common": "engines/common",
        "engine_kokoro": "engines/kokoro",
        f"engine_{engine}": f"engines/{engine}",
    }.items():
        link = src / name
        if not link.exists():
            link.symlink_to(ROOT / rel)
    env = {
        **os.environ,
        "PYTHONPATH": str(src),
        "ENGINE_MODULE": f"engine_{engine}.engine",
        "ENGINE_HOST": "127.0.0.1",
        "ENGINE_PORT": str(PORT),
        "ENGINE_DEVICE": os.environ.get("ENGINE_DEVICE", "cuda"),
        "HF_HOME": os.environ.get("HF_HOME", str(Path.home() / ".local/share/kotoba/models/hf")),
        "ENGINE_IDLE_UNLOAD_S": "0",
    }
    proc = subprocess.Popen([python, "-m", "common.run"], env=env, stdout=log.open("w"), stderr=subprocess.STDOUT)
    for _ in range(120):
        try:
            if request("GET", "/health", timeout=2)[0] == 200:
                return proc
        except OSError:
            pass
        if proc.poll() is not None:
            raise SystemExit(f"{engine}: engine exited, see {log}")
        time.sleep(1)
    raise SystemExit(f"{engine}: engine didn't start, see {log}")


def load(engine: str) -> None:
    request("POST", "/load", {})
    for _ in range(1800):
        _, h = request("GET", "/health", timeout=5)
        if h.get("warm"):
            return
        if h.get("status") == "error":
            raise SystemExit(f"{engine}: {h.get('error')}")
        time.sleep(1)
    raise SystemExit(f"{engine}: didn't load")


def record(python: str, engine: str, voice: dict, dst: Path) -> str:
    text = text_for(python, voice.get("language"))
    best = None
    for i in range(ATTEMPTS):
        status, d = request("POST", "/synthesize", {"text": text, "voice": voice["id"], "seed": 1000 + 17 * i})
        if status != 200:
            return f"FAILED {status} {str(d)[:120]}"
        if best is None or (best["meta"]["degraded"] and not d["meta"]["degraded"]):
            best = d
        if not d["meta"]["degraded"]:
            break
    wav = base64.b64decode(best["audio_wav_b64"])
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", "-", "-ac", "1", "-c:a", "libopus", "-b:a", "24k", "-application", "voip", str(dst)],
        input=wav,
        check=True,
    )
    flag = " DEGRADED" if best["meta"]["degraded"] else ""
    return f"{best['duration_s']:.1f}s{flag}"


def level(python: str) -> None:
    """Gives every sample the volume voices have in a book (a gain in the
    file's header, so doing it again changes nothing)."""
    code = (
        "import sys; from pathlib import Path; from app.services import voice_levels as v, ogg_opus\n"
        "for p in sorted(Path(sys.argv[1]).glob('*/*.opus')):\n"
        "    old = p.read_bytes(); level = v.measure(old)\n"
        "    new = ogg_opus.with_gain(old, v._gain(level)) if level else old\n"
        "    if new != old: p.write_bytes(new)\n"
    )
    subprocess.run([python, "-c", code, str(OUT)], env={**os.environ, "PYTHONPATH": str(ROOT / "apps/api")}, check=True)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--python", required=True, help="python of the desktop runtime (has the engines' packages)")
    ap.add_argument("--engines", default="kokoro,kitten,zonos,voxcpm")
    ap.add_argument("--only-missing", action="store_true")
    ap.add_argument("--level-only", action="store_true", help="only even out the volume of the samples there are")
    args = ap.parse_args()
    if args.level_only:
        level(args.python)
        return

    index_path = OUT / "index.json"
    index = json.loads(index_path.read_text()) if index_path.exists() else {}
    logs = WORK
    print(f"engine logs: {logs}")
    problems = []
    for engine in args.engines.split(","):
        proc = start_engine(args.python, engine, logs / f"{engine}.log")
        try:
            load(engine)
            _, voices = request("GET", "/voices")
            voices = voices["voices"] if isinstance(voices, dict) and "voices" in voices else voices
            (OUT / engine).mkdir(parents=True, exist_ok=True)
            entries = []
            for v in voices:
                if v.get("blend") or v.get("made") or v.get("user_uploaded"):
                    continue  # the user's own mixes and uploads aren't shipped
                dst = OUT / engine / f"{v['id']}.opus"
                if args.only_missing and dst.exists():
                    result = "kept"
                else:
                    result = record(args.python, engine, v, dst)
                print(f"{engine}/{v['id']}: {result}", flush=True)
                if result.startswith("FAILED") or "DEGRADED" in result:
                    problems.append(f"{engine}/{v['id']}: {result}")
                if dst.exists():
                    entries.append(
                        {k: v.get(k) for k in ("id", "name", "gender", "description", "language", "language_label")}
                    )
            index[engine] = entries
            index_path.write_text(json.dumps(index, ensure_ascii=False, indent=1) + "\n")
        finally:
            proc.terminate()
            proc.wait(timeout=60)
    level(args.python)
    if problems:
        print("\nNeeds a listen:\n  " + "\n  ".join(problems))
        sys.exit(1)


if __name__ == "__main__":
    main()
