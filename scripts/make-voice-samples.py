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

# Two sentences written for Kotoba, the same scene in every language.
TEXTS = {
    "en-US": "The rain had stopped by the time she reached the harbor. Somewhere behind the warehouses a bell rang twice, and the gulls rose all at once into the gray morning.",
    "en-GB": "The rain had stopped by the time she reached the harbour. Somewhere behind the warehouses a bell rang twice, and the gulls rose all at once into the grey morning.",
    "nl": "Het was al gestopt met regenen toen ze de haven bereikte. Ergens achter de pakhuizen luidde een klok twee keer, en de meeuwen stegen tegelijk op in de grijze ochtend.",
    "de": "Der Regen hatte aufgehört, als sie den Hafen erreichte. Irgendwo hinter den Lagerhäusern läutete zweimal eine Glocke, und die Möwen stiegen zugleich in den grauen Morgen auf.",
    "fr": "La pluie avait cessé lorsqu'elle atteignit le port. Quelque part derrière les entrepôts, une cloche sonna deux fois, et les mouettes s'envolèrent ensemble dans le matin gris.",
    "es": "Ya había dejado de llover cuando llegó al puerto. En algún lugar detrás de los almacenes sonó una campana dos veces, y las gaviotas se alzaron a la vez hacia la mañana gris.",
    "it": "La pioggia era cessata quando arrivò al porto. Da qualche parte dietro i magazzini una campana suonò due volte, e i gabbiani si alzarono tutti insieme nel mattino grigio.",
    "pt-BR": "A chuva já tinha parado quando ela chegou ao porto. Em algum lugar atrás dos armazéns um sino tocou duas vezes, e as gaivotas levantaram voo juntas na manhã cinzenta.",
    "pt": "A chuva já tinha parado quando ela chegou ao porto. Algures atrás dos armazéns um sino tocou duas vezes, e as gaivotas levantaram voo ao mesmo tempo na manhã cinzenta.",
    "da": "Regnen var holdt op, da hun nåede havnen. Et sted bag pakhusene ringede en klokke to gange, og mågerne lettede alle på én gang ind i den grå morgen.",
    "no": "Regnet hadde stilnet da hun kom fram til havna. Et sted bak lagerbygningene ringte en klokke to ganger, og måkene lettet alle på en gang inn i den grå morgenen.",
    "sv": "Regnet hade upphört när hon kom fram till hamnen. Någonstans bakom magasinen ringde en klocka två gånger, och måsarna lyfte alla på en gång mot den grå morgonen.",
    "fi": "Sade oli lakannut, kun hän saapui satamaan. Jossain varastojen takana kello soi kahdesti, ja lokit nousivat yhtä aikaa harmaaseen aamuun.",
    "pl": "Deszcz przestał padać, zanim dotarła do portu. Gdzieś za magazynami dzwon uderzył dwa razy, a mewy wzbiły się naraz w szary poranek.",
    "cs": "Než došla do přístavu, přestalo pršet. Někde za skladišti dvakrát zazvonil zvon a racci se najednou vznesli do šedého rána.",
    "ro": "Ploaia se oprise până când ea a ajuns în port. Undeva în spatele depozitelor un clopot a bătut de două ori, iar pescărușii s-au ridicat deodată în dimineața cenușie.",
    "ru": "Дождь уже прекратился, когда она дошла до гавани. Где-то за складами дважды прозвонил колокол, и чайки разом поднялись в серое утро.",
    "uk": "Дощ уже вщух, коли вона дійшла до гавані. Десь за складами двічі вдарив дзвін, і чайки разом знялися в сірий ранок.",
    "tr": "Limana vardığında yağmur dinmişti. Depoların arkasında bir yerde bir çan iki kez çaldı ve martılar hep birlikte gri sabaha doğru havalandı.",
    "hi": "जब वह बंदरगाह पहुँची, तब तक बारिश रुक चुकी थी। गोदामों के पीछे कहीं एक घंटी दो बार बजी, और सारे पक्षी एक साथ धूसर सुबह में उड़ गए।",
    "ko": "그녀가 항구에 도착했을 때 비는 이미 그쳐 있었다. 창고들 뒤 어딘가에서 종이 두 번 울렸고, 갈매기들이 한꺼번에 잿빛 아침 속으로 날아올랐다.",
    "sw": "Mvua ilikuwa imekoma alipofika bandarini. Mahali fulani nyuma ya maghala kengele ililia mara mbili, na shakwe wote wakaruka pamoja kuelekea asubuhi ya kijivu.",
}
ALIASES = {"en": "en-US", "pt-PT": "pt", "nb": "no"}
ATTEMPTS = 6  # takes per voice (each one already guarded and retried by the engine)


def text_for(language: str | None) -> str:
    lang = ALIASES.get(language or "", language or "en-US")
    if lang in TEXTS:
        return TEXTS[lang]
    base = lang.split("-")[0]
    return TEXTS.get(ALIASES.get(base, base), TEXTS["en-US"])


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


def record(engine: str, voice: dict, dst: Path) -> str:
    text = text_for(voice.get("language"))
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


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--python", required=True, help="python of the desktop runtime (has the engines' packages)")
    ap.add_argument("--engines", default="kokoro,kitten,zonos,voxcpm")
    ap.add_argument("--only-missing", action="store_true")
    args = ap.parse_args()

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
                if v.get("blend") or v.get("user_uploaded"):
                    continue  # the user's own mixes and uploads aren't shipped
                dst = OUT / engine / f"{v['id']}.opus"
                if args.only_missing and dst.exists():
                    result = "kept"
                else:
                    result = record(engine, v, dst)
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
    if problems:
        print("\nNeeds a listen:\n  " + "\n  ".join(problems))
        sys.exit(1)


if __name__ == "__main__":
    main()
