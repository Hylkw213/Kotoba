# Third-party notices

Kotoba's own code is licensed under the PolyForm Noncommercial License
1.0.0 (see `LICENSE`). Kotoba ships alongside, and inside its Docker images
bundles, third-party software that is **not** covered by that license:
each component below stays under its own license, listed here. Nothing in
`LICENSE` restricts your rights under these components' licenses.

Where the components live:

- **Desktop app** (AppImage, `.deb`, `.pacman`, `.tar.gz`, AUR
  `kotoba-audiobooks-bin`): Electron and Kotoba's launcher code. This file
  and `LICENSE` are installed next to the app's `resources/`.
- **`ghcr.io/hylkw213/kotoba-api`**: the FastAPI server, the text pipeline
  and the prebuilt web UI. This file and `LICENSE` are at `/licenses/`.
- **`ghcr.io/hylkw213/kotoba-kokoro`** (`-cpu` / `-rocm`): the Kokoro TTS
  engine. This file and `LICENSE` are at `/licenses/`.

Every Python package in the images keeps its own license file under
`/usr/local/lib/python3.12/site-packages/<package>.dist-info/`, and every
Debian package keeps its copyright file under
`/usr/share/doc/<package>/copyright`. Those are the authoritative texts;
this file is a summary of the components that matter, checked against each
project's own metadata (PyPI, Hugging Face, Debian) in October 2026.

## Corresponding source for GPL/LGPL components

The GPL and LGPL components below are unmodified upstream builds. Their
source is available from the upstream projects linked here and, for
Debian packages, from `deb-src` / https://sources.debian.org for the
exact version installed in the image (`dpkg -s <package>` inside the
container shows it). If you can't find the source for a version Kotoba
shipped, open an issue at https://github.com/Hylkw213/Kotoba/issues and
it will be provided.

## Desktop app

| Component | License | Notes |
|---|---|---|
| [Electron](https://www.electronjs.org/) | MIT | The app's runtime, bundled. Its own `LICENSE.electron.txt` and Chromium's `LICENSES.chromium.html` (Chromium is BSD-3-Clause plus the many licenses listed there) ship in the app directory. |

The launcher has no runtime npm dependencies (see `apps/desktop/electron-builder.yml`).

## Kokoro engine image (`kotoba-kokoro`)

| Component | License | Notes |
|---|---|---|
| [Kokoro](https://github.com/hexgrad/kokoro) (`kokoro` 0.9.4) | Apache-2.0 | The TTS inference code. |
| [Kokoro-82M](https://huggingface.co/hexgrad/Kokoro-82M) model weights and voices | Apache-2.0 | Not in the image: downloaded from Hugging Face on first use into the models folder. |
| [misaki](https://github.com/hexgrad/misaki) (`misaki` 0.9.4, without its `[en]` extra) | Apache-2.0 | Kokoro's grapheme-to-phoneme frontend. Its dependency `addict` is MIT. |
| [eSpeak NG](https://github.com/espeak-ng/espeak-ng) (Debian `espeak-ng`) | GPL-3.0-or-later | eSpeak NG (GPL-3.0-or-later) is installed in the Kokoro engine image as the Debian `espeak-ng` package and is used only as a separate program: the engine runs the `espeak-ng` executable as a subprocess and exchanges text and phonemes with it through command-line arguments and standard output. It is not linked into or loaded by any Kotoba process, and no GPL Python packages (phonemizer, espeakng-loader) are included. Source: https://github.com/espeak-ng/espeak-ng and Debian source packages. |
| [spaCy](https://spacy.io/) | MIT | Pulled in by misaki for English tokenization, with its own dependencies (thinc, blis, srsly, catalogue, confection, weasel, typer, ...: MIT / BSD). |
| [en_core_web_sm](https://huggingface.co/spacy/en_core_web_sm) 3.8.0 | MIT | spaCy's small English pipeline, baked into the image. |
| [num2words](https://github.com/savoirfairelinux/num2words) 0.5.14 | LGPL-2.1 | Number-to-words for misaki. Unmodified upstream release, imported in-process as a separate Python package; you can replace it with your own build (`pip install` over it in the image). Its dependency `docopt` is MIT. |
| [attrs](https://github.com/python-attrs/attrs) | MIT | Imported by Kokoro. |
| [certifi](https://github.com/certifi/python-certifi), [tqdm](https://github.com/tqdm/tqdm) | MPL-2.0, MPL-2.0 AND MIT | Unmodified; pulled in by huggingface_hub / transformers. |
| [PyTorch](https://pytorch.org/) 2.9.1 / torchaudio 2.9.1 | BSD-3-Clause / BSD-2-Clause | The wheel bundles further third-party code under its own licenses (listed in the wheel's `dist-info`); the `-rocm` image's wheel also bundles AMD's ROCm runtime libraries (MIT / University of Illinois-NCSA, per library). |
| [Transformers](https://github.com/huggingface/transformers), [huggingface_hub](https://github.com/huggingface/huggingface_hub) | Apache-2.0 | |
| [loguru](https://github.com/Delgan/loguru), [addict](https://github.com/mewwts/addict) | MIT | |
| [soundfile](https://github.com/bastibe/python-soundfile) | BSD-3-Clause | |
| [libsndfile](https://github.com/libsndfile/libsndfile) (Debian `libsndfile1`) | LGPL-2.1-or-later | |
| [FFmpeg](https://ffmpeg.org/) (Debian `ffmpeg`) | GPL-2.0-or-later | Debian's build enables GPL components, so the build as a whole is GPL. |
| [FastAPI](https://github.com/fastapi/fastapi), [Uvicorn](https://github.com/encode/uvicorn), python-multipart | MIT, BSD-3-Clause, Apache-2.0 | The engine's HTTP server. |
| [Python](https://www.python.org/) 3.12 (`python:3.12-slim`, Debian base) | PSF-2.0 (Python); Debian packages per their copyright files | |

## API image (`kotoba-api`)

| Component | License | Notes |
|---|---|---|
| [pypdfium2](https://github.com/pypdfium2-team/pypdfium2) 5.14.0 | Apache-2.0 OR BSD-3-Clause (some docs/data CC-BY-4.0) | PDF text, geometry and rendering. |
| [PDFium](https://pdfium.googlesource.com/pdfium/) (`libpdfium.so`, bundled in the pypdfium2 wheel, built by [pdfium-binaries](https://github.com/bblanchon/pdfium-binaries)) | BSD-3-Clause | Statically includes: abseil (Apache-2.0), AGG 2.3 (BSD-style), fast_float (MIT / Apache-2.0), FreeType (FreeType License), ICU (Unicode-3.0), Little CMS (MIT), libjpeg-turbo (IJG / BSD-3-Clause), OpenJPEG (BSD-2-Clause), libpng (libpng license), zlib (zlib), simdutf (MIT / Apache-2.0), llvm-libc (Apache-2.0 WITH LLVM-exception); pdfium-binaries' build scripts are MIT. License texts: `pypdfium2-*.dist-info/licenses/data/linux_x64/BUILD_LICENSES/`. |
| [pytesseract](https://github.com/madmaze/pytesseract) 0.3.13 | Apache-2.0 | Runs the `tesseract` program as a subprocess. |
| [Tesseract OCR](https://github.com/tesseract-ocr/tesseract) (Debian `tesseract-ocr`, `tesseract-ocr-eng`) | Apache-2.0 | OCR for scanned pages; a separate program. |
| [Leptonica](https://github.com/DanBloomberg/leptonica) (Debian `liblept5`, a Tesseract dependency) | BSD-2-Clause-style (Leptonica license) | |
| [FFmpeg](https://ffmpeg.org/) (Debian `ffmpeg`) | GPL-2.0-or-later | Audio export. |
| [wtpsplit-lite](https://github.com/superlinear-ai/wtpsplit-lite) | MIT | Sentence splitting. |
| [sat-3l-sm](https://huggingface.co/segment-any-text/sat-3l-sm) model | MIT | Baked into the image. |
| [ONNX Runtime](https://github.com/microsoft/onnxruntime), [tokenizers](https://github.com/huggingface/tokenizers), huggingface_hub | MIT, Apache-2.0, Apache-2.0 | wtpsplit-lite's dependencies. |
| [NLTK](https://www.nltk.org/) | Apache-2.0 | Fallback sentence splitter. |
| NLTK `punkt_tab` data | Not stated in the NLTK data index | Baked into the image; distributed by the NLTK project with NLTK (Apache-2.0). |
| [num2words](https://github.com/savoirfairelinux/num2words) 0.5.14 | LGPL-2.1 | Number normalization. Unmodified upstream release, imported in-process as a separate Python package; you can replace it with your own build (`pip install` over it in the image). Its dependency `docopt` is MIT. |
| [inflect](https://github.com/jaraco/inflect) | MIT | |
| [Pillow](https://python-pillow.github.io/) | MIT-CMU | Image decoding. |
| [lxml](https://lxml.de/) 6.1 | BSD-3-Clause | EPUB parsing (textpipe's own `epub_reader.py`; EbookLib, AGPL, is no longer used). Built from source in the api image and dynamically linked against Debian's libxml2, libxslt and libexslt (MIT) and zlib (zlib); no GNU libiconv is bundled (the PyPI binary wheel, which does bundle it, is not used in published images). |
| [Pydantic](https://github.com/pydantic/pydantic), [FastAPI](https://github.com/fastapi/fastapi), [Starlette](https://github.com/encode/starlette), [aiosqlite](https://github.com/omnilib/aiosqlite), [PyYAML](https://github.com/yaml/pyyaml) | MIT, MIT, BSD-3-Clause, MIT, MIT | |
| [Uvicorn](https://github.com/encode/uvicorn), [HTTPX](https://github.com/encode/httpx) | BSD-3-Clause | |
| [certifi](https://github.com/certifi/python-certifi), [tqdm](https://github.com/tqdm/tqdm) | MPL-2.0, MPL-2.0 AND MIT | Unmodified; pulled in by huggingface_hub / nltk. |
| [React](https://react.dev/), React DOM, [Zustand](https://github.com/pmndrs/zustand) | MIT | Compiled into the web UI's JavaScript bundle. |
| [Python](https://www.python.org/) 3.12 (`python:3.12-slim`, Debian base) | PSF-2.0 (Python); Debian packages per their copyright files | |

## Not distributed

The Qwen3-TTS engine (`engines/qwen3tts`) and its dependencies are part of
the source repository but aren't published as an image or used by the
desktop app, so they aren't listed here.
