#!/usr/bin/env python3
"""Makes `engines/zonos/voices.npz`: the native voices of the Zonos 3
languages that have no preset voice of their own (`NATIVE` in
engines/zonos/engine.py).

Zonos has no language token: it reads in the language of the voice it is
given. Given no voice, it reads a text in that text's own language, in a
voice it picks from the seed. Each native voice is such a take: the passage
below, read with no voice, at the seed listed in `PICKS`. Its codec codes are
then given to the model as the voice (a reference prefix, the way the presets
work), and the model reads on in that language and that voice.

The seeds were picked on 2026-12-22 by having Whisper "small" listen: of
many seeds, takes it heard in the right language and close to the text, one
woman and one man per language (median pitch), then checked on new sentences
read with the voice. A take depends on the device and library versions as
well as the seed, so run this on the machine the voices were made on (a
Radeon RX 7900 XT, ROCm build of the desktop runtime), or pick seeds anew.

    HF_HOME=~/.local/share/kotoba/models/hf \\
        ~/.local/share/kotoba/runtime/venv-rocm-*/bin/python scripts/make-zonos-voices.py

Needs the Zonos model downloaded (turn it on in the app once) and a GPU.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "engines"))

import numpy as np  # noqa: E402
import torch  # noqa: E402
from transformers import AutoModel  # noqa: E402

from common.hf_download import snapshot  # noqa: E402
from zonos import engine as zonos  # noqa: E402

PASSAGE = {
    "cs": "Ráno bylo chladné a nad řekou ležela mlha. Anna si oblékla kabát, vzala košík a vydala se na trh.",
    "da": "Morgenen var kold, og tågen lå over floden. Anna tog sin frakke på, tog kurven og gik mod torvet.",
    "fi": "Aamu oli kylmä, ja sumu lepäsi joen yllä. Anna puki takin päälleen, otti korin ja lähti torille.",
    "ja": "朝は寒く、川の上には霧がかかっていました。花子さんはコートを着て、かごを持ち、市場へ向かって歩いていきました。",
    "nl": "De ochtend was koud en de mist hing boven de rivier. Anna trok haar jas aan, pakte de mand en liep naar de markt.",
    "no": "Morgenen var kald, og tåken lå over elven. Anna tok på seg kåpen, tok kurven og gikk mot torget.",
    "pl": "Poranek był chłodny, a nad rzeką wisiała mgła. Anna włożyła płaszcz, wzięła koszyk i ruszyła na targ.",
    "ro": "Dimineața era rece, iar ceața plutea deasupra râului. Ana și-a pus haina, a luat coșul și a pornit spre piață.",
    "ru": "Утро было холодным, и над рекой стоял туман. Анна надела пальто, взяла корзину и пошла на рынок.",
    "sv": "Morgonen var kall och dimman låg över floden. Anna tog på sig kappan, tog korgen och gick mot torget.",
    "tr": "Sabah soğuktu ve nehrin üzerinde sis vardı. Anna paltosunu giydi, sepetini aldı ve pazara doğru yürüdü.",
    "uk": "Ранок був холодним, і над річкою стояв туман. Анна вдягла пальто, взяла кошик і пішла на ринок.",
}

# Voice id -> the seed of its take.
PICKS: dict[str, int] = {
    "cs_Tereza": 44,
    "cs_Jakub": 10,
    "da_Freja": 11,
    "da_Mads": 201,
    "fi_Aino": 2,
    "fi_Eero": 10,
    "ja_Haruka": 9,
    "ja_Kenji": 20,
    "nl_Femke": 1,
    "nl_Joris": 3,
    "no_Ingrid": 33,
    "no_Lars": 4,
    "pl_Zofia": 3,
    "pl_Piotr": 14,
    "ro_Ioana": 46,
    "ro_Andrei": 3,
    "ru_Natalia": 10,
    "ru_Dmitri": 7,
    "sv_Astrid": 11,
    "sv_Erik": 5,
    "tr_Elif": 9,
    "tr_Emre": 10,
    "uk_Oksana": 110,
    "uk_Taras": 303,
}

OUT = ROOT / "engines/zonos/voices.npz"


def main() -> None:
    want = {f"{code}_{name}" for code, voices in zonos.NATIVE.items() for name, _, _ in voices}
    if set(PICKS) != want:
        sys.exit(f"PICKS and NATIVE differ: {sorted(set(PICKS) ^ want)}")
    if not torch.cuda.is_available():
        sys.exit("needs a GPU: the seeds were picked on one")
    local = snapshot(zonos.REPO_ID, zonos.REVISION, None, lambda *_: None, 0, 100)
    model = AutoModel.from_pretrained(local, trust_remote_code=True).to("cuda").eval()
    # The voices there are stay as they are; --all makes them again.
    codes: dict[str, np.ndarray] = {}
    if OUT.exists() and "--all" not in sys.argv:
        with np.load(OUT) as old:
            codes = {k: old[k] for k in old.files if k in PICKS}
    for voice_id, seed in sorted(PICKS.items()):
        if voice_id in codes:
            continue
        code = voice_id.partition("_")[0]
        with torch.inference_mode():
            out = model.generate(PASSAGE[code], language=zonos.LANGUAGES[code], seed=seed)
        codes[voice_id] = out.codes.cpu().numpy().astype(np.int16)  # ids < 4096
        print(f"{voice_id}: seed {seed}, {len(out.codes) / 15:.1f} s")
    np.savez_compressed(OUT, **codes)
    print(f"wrote {OUT.relative_to(ROOT)} ({OUT.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
