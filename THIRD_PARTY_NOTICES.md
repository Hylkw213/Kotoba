# Third-party notices

Kotoba's own code is licensed under the GNU Affero General Public License
v3.0 or later (see `LICENSE`). Kotoba ships with, and on first run installs,
third-party software that is **not** covered by that license: each
component below stays under its own license, listed here. Nothing in
`LICENSE` restricts your rights under these components' licenses.

Where the components come from (ADR 0028):

- **Shipped in the desktop app** (AppImage, `.deb`, `.pacman`, `.tar.gz`,
  AUR `kotoba-audiobooks-bin`): Electron, `uv`, Kotoba's own Python source
  and the prebuilt web UI. This file and `LICENSE` are installed next to
  the app's `resources/`.
- **Installed on first run**: the app's bundled `uv` downloads a Python
  3.12 build and the Python packages below from their upstream sources
  (python-build-standalone, PyPI, download.pytorch.org) into
  `~/.local/share/kotoba/runtime`, at the exact versions pinned in
  `apps/desktop/runtime/requirements-*.txt`. Kotoba doesn't redistribute
  these; each package's license file is in that runtime under
  `lib/python3.12/site-packages/<package>.dist-info/`, which is the
  authoritative text. This file is a summary of the components that
  matter, checked against each project's own metadata in October 2026.
- **From your distribution** (Linux): ffmpeg, eSpeak NG and Tesseract, which
  the app runs as separate programs and doesn't ship. **On Windows** the
  installer ships them (see "Programs bundled on Windows" below).

## Desktop app

| Component | License | Notes |
|---|---|---|
| [Electron](https://www.electronjs.org/) | MIT | The app's runtime, bundled. Its own `LICENSE.electron.txt` and Chromium's `LICENSES.chromium.html` (Chromium is BSD-3-Clause plus the many licenses listed there) ship in the app directory. |
| [uv](https://github.com/astral-sh/uv) | MIT OR Apache-2.0 | Bundled as `resources/bin/uv`; builds the Python runtime on first run. |
| [React](https://react.dev/), React DOM, [Zustand](https://github.com/pmndrs/zustand) | MIT | Compiled into the web UI's JavaScript bundle. |
| [OpenDyslexic](https://opendyslexic.org/) (via [Fontsource](https://fontsource.org/)) | OFL-1.1 | Font offered in the reading settings, shipped with the web UI. License text: `licenses/OpenDyslexic-OFL.txt` in the web UI's files. |
| [PDF.js](https://mozilla.github.io/pdf.js/) | Apache-2.0 | Shows the pages of PDFs. Bundled with the web UI; its license and data files are in `pdfjs/` there, each with its own license next to it: Adobe's CMap resources (BSD-3-Clause), the Foxit (BSD-3-Clause) and Liberation (GPL-2.0 with a font exception) standard fonts, a CMYK color profile (CC0), and the OpenJPEG (BSD-2-Clause), PDFium JBIG2 (BSD-3-Clause; the wrapper Apache-2.0) and qcms (MIT) decoders. |

The launcher has no runtime npm dependencies (see `apps/desktop/electron-builder.yml`).

## Python runtime (installed on first run)

Used by the api (text pipeline, HTTP server) and the Kokoro engine, which
share one runtime.

| Component | License | Notes |
|---|---|---|
| [Python](https://www.python.org/) 3.12 ([python-build-standalone](https://github.com/astral-sh/python-build-standalone)) | PSF-2.0 | The build statically includes further libraries (OpenSSL, SQLite, zlib, ...) under their own licenses, listed in the build's own license file. |
| [Kokoro](https://github.com/hexgrad/kokoro) (`kokoro` 0.9.4) | Apache-2.0 | The TTS inference code. `engines/kokoro/frontend.py` is adapted from its `pipeline.py` (changes listed in the file). |
| [Kokoro-82M](https://huggingface.co/hexgrad/Kokoro-82M) model weights and voices | Apache-2.0 | Downloaded from Hugging Face on first use into the models folder. On a CPU the weights come as an [ONNX export](https://huggingface.co/onnx-community/Kokoro-82M-v1.0-ONNX-timestamped) by onnx-community (Apache-2.0). |
| [misaki](https://github.com/hexgrad/misaki) (`misaki` 0.9.4, without its `[en]` extra) | Apache-2.0 | Kokoro's grapheme-to-phoneme frontend. Its dependency `addict` is MIT. |
| [spaCy](https://spacy.io/) | MIT | Used by misaki for English tokenization, with its own dependencies (thinc, blis, srsly, catalogue, confection, weasel, typer, ...: MIT / BSD). |
| [en_core_web_sm](https://huggingface.co/spacy/en_core_web_sm) 3.8.0 | MIT | spaCy's small English pipeline. |
| [CMU Pronouncing Dictionary](http://www.speech.cs.cmu.edu/cgi-bin/cmudict) 0.7b (via the [`cmudict`](https://github.com/prosegrinder/python-cmudict) package) | BSD-2-Clause | Carnegie Mellon University, copyright 1993-2015. Shipped as a data file (first pronunciation of each alphabetic entry) in `engines/kokoro/data/cmudict.dict` with its license text in `engines/kokoro/data/CMUDICT-LICENSE`; the Kokoro engine uses it for proper-name pronunciations. Its words alone, in `packages/textpipe/textpipe/data/english_words.txt` (with the same license text next to it), tell textpipe which words were cut in two at a line end. |
| [jieba](https://github.com/fxsj/jieba), [pypinyin](https://github.com/mozillazg/python-pinyin), [cn2an](https://github.com/Ailln/cn2an) (with `proces`), [ordered-set](https://github.com/rspeer/ordered-set) | MIT | Chinese: words, pinyin and numbers, for Kokoro's Chinese voices and for looking up words. |
| [fugashi](https://github.com/polm/fugashi), [unidic-lite](https://github.com/polm/unidic-lite), [jaconv](https://github.com/ikegami-yukino/jaconv), [mojimoji](https://github.com/studio-ousia/mojimoji) | MIT AND BSD-3-Clause, MIT, MIT, Apache-2.0 | Japanese: words, base forms and readings. fugashi's wheel contains MeCab (BSD-3-Clause); unidic-lite contains UniDic 2.1.2 by the UniDic Consortium, used under its BSD-3-Clause option. |
| [num2words](https://github.com/savoirfairelinux/num2words) 0.5.14 | LGPL-2.1 | Number-to-words for misaki. Unmodified upstream release, imported in-process as a separate Python package; you can replace it with your own build (`uv pip install` over it in the runtime venv). Its dependency `docopt` is MIT. |
| [attrs](https://github.com/python-attrs/attrs) | MIT | Imported by Kokoro. |
| [certifi](https://github.com/certifi/python-certifi), [tqdm](https://github.com/tqdm/tqdm) | MPL-2.0, MPL-2.0 AND MIT | Unmodified; pulled in by huggingface_hub / transformers. |
| [PyTorch](https://pytorch.org/) 2.14.1 | BSD-3-Clause | The wheel bundles further third-party code under its own licenses (listed in the wheel's `dist-info`); the ROCm (`+rocm7.2`) wheel, installed on computers with an AMD GPU, also bundles AMD's ROCm runtime libraries (MIT / University of Illinois-NCSA, per library). |
| [Transformers](https://github.com/huggingface/transformers), [huggingface_hub](https://github.com/huggingface/huggingface_hub) | Apache-2.0 | |
| [loguru](https://github.com/Delgan/loguru), [addict](https://github.com/mewwts/addict) | MIT | |
| [soundfile](https://github.com/bastibe/python-soundfile) | BSD-3-Clause | Its wheel bundles [libsndfile](https://github.com/libsndfile/libsndfile) (LGPL-2.1-or-later) as a separate shared library. |
| [FastAPI](https://github.com/fastapi/fastapi), [Uvicorn](https://github.com/encode/uvicorn), python-multipart | MIT, BSD-3-Clause, Apache-2.0 | The engine's HTTP server. |
| [pypdfium2](https://github.com/pypdfium2-team/pypdfium2) 5.14.0 | Apache-2.0 OR BSD-3-Clause (some docs/data CC-BY-4.0) | PDF text, geometry and rendering. |
| [PDFium](https://pdfium.googlesource.com/pdfium/) (`libpdfium.so`, bundled in the pypdfium2 wheel, built by [pdfium-binaries](https://github.com/bblanchon/pdfium-binaries)) | BSD-3-Clause | Statically includes: abseil (Apache-2.0), AGG 2.3 (BSD-style), fast_float (MIT / Apache-2.0), FreeType (FreeType License), ICU (Unicode-3.0), Little CMS (MIT), libjpeg-turbo (IJG / BSD-3-Clause), OpenJPEG (BSD-2-Clause), libpng (libpng license), zlib (zlib), simdutf (MIT / Apache-2.0), llvm-libc (Apache-2.0 WITH LLVM-exception); pdfium-binaries' build scripts are MIT. License texts: `pypdfium2-*.dist-info/licenses/data/linux_x64/BUILD_LICENSES/`. |
| [pytesseract](https://github.com/madmaze/pytesseract) 0.3.13 | Apache-2.0 | Runs the `tesseract` program as a subprocess. |
| [wtpsplit-lite](https://github.com/superlinear-ai/wtpsplit-lite) | MIT | Sentence splitting. |
| [sat-3l-sm](https://huggingface.co/segment-any-text/sat-3l-sm) model | MIT | Downloaded from Hugging Face on first run into the models folder. |
| [ONNX Runtime](https://github.com/microsoft/onnxruntime), [tokenizers](https://github.com/huggingface/tokenizers), huggingface_hub | MIT, Apache-2.0, Apache-2.0 | wtpsplit-lite's dependencies. ONNX Runtime also runs Kokoro on a CPU. |
| [NLTK](https://www.nltk.org/) | Apache-2.0 | Fallback sentence splitter. |
| NLTK `punkt_tab` data | Not stated in the NLTK data index | Downloaded from the NLTK project on first run into the models folder; distributed by the NLTK project with NLTK (Apache-2.0). |
| [inflect](https://github.com/jaraco/inflect) | MIT | |
| [Pillow](https://python-pillow.github.io/) | MIT-CMU | Image decoding. |
| [markdown-it-py](https://github.com/executablebooks/markdown-it-py) 4.3 (with mdurl) | MIT | Reading Markdown files. Downloaded from PyPI by `uv` on the user's machine, not redistributed by Kotoba (ADR 0028). |
| [lxml](https://lxml.de/) 6.1 | BSD-3-Clause | EPUB parsing (textpipe's own `epub_reader.py`; EbookLib, AGPL, is no longer used). The PyPI binary wheel, which statically links libxml2, libxslt and libexslt (MIT), zlib (zlib) and GNU libiconv (LGPL-2.1); downloaded from PyPI by `uv` on the user's machine, not redistributed by Kotoba (ADR 0028). |
| [Pydantic](https://github.com/pydantic/pydantic), [FastAPI](https://github.com/fastapi/fastapi), [Starlette](https://github.com/encode/starlette), [aiosqlite](https://github.com/omnilib/aiosqlite), [PyYAML](https://github.com/yaml/pyyaml) | MIT, MIT, BSD-3-Clause, MIT, MIT | |
| [Uvicorn](https://github.com/encode/uvicorn), [HTTPX](https://github.com/encode/httpx) | BSD-3-Clause | |

### Language learning

The Python packages are part of the runtime above. The models and
dictionaries are downloaded only when a book first needs them (ADR 0053);
Kotoba doesn't redistribute them. The list of JLPT levels is shipped with the
app.

| Component | License | Notes |
|---|---|---|
| [simplemma](https://github.com/adbar/simplemma) | MIT | Base forms of words ("hablaba" to "hablar"). |
| [genanki](https://github.com/kerrickstaley/genanki) | MIT | Writes the Anki decks. |
| [CTranslate2](https://github.com/OpenNMT/CTranslate2), [SentencePiece](https://github.com/google/sentencepiece) | MIT, Apache-2.0 | Run the translation model. |
| [LaBSE](https://huggingface.co/sentence-transformers/LaBSE), as an [ONNX export](https://huggingface.co/Xenova/LaBSE) | Apache-2.0 | Matches the sentences of two editions. |
| [MADLAD-400 3B](https://huggingface.co/google/madlad400-3b-mt), as a [CTranslate2 conversion](https://huggingface.co/Nextcloud-AI/madlad400-3b-mt-ct2-int8) | Apache-2.0 | Machine translation. |
| [CC-CEDICT](https://www.mdbg.net/chinese/dictionary?page=cc-cedict) | CC BY-SA 4.0 | Chinese to English. |
| [JMdict](https://www.edrdg.org/jmdict/j_jmdict.html) | CC BY-SA 4.0 | Japanese dictionary, property of the Electronic Dictionary Research and Development Group and used in conformance with the Group's [licence](https://www.edrdg.org/edrdg/licence.html). |
| [KANJIDIC2](https://www.edrdg.org/wiki/index.php/KANJIDIC_Project) | CC BY-SA 4.0 | What each kanji means and how it is read; property of the Electronic Dictionary Research and Development Group, like JMdict. |
| [Tatoeba](https://tatoeba.org) | CC BY 2.0 FR | The Japanese example sentences and their translations, as JMdict's file has them. |
| JLPT levels (`app/jlpt_words.txt`) | CC BY-SA 4.0 | From [Jonathan Waller's JLPT Resources](http://www.tanos.co.uk/jlpt/) (CC BY), as tied to JMdict's entries by [yomitan-jlpt-vocab](https://github.com/stephenmk/yomitan-jlpt-vocab) (CC BY-SA 4.0), with other spellings from JMdict. Changed: merged into one list, a few words added or corrected (`scripts/gen_jlpt_words.py`). |
| [WikDict](https://www.wikdict.com/), [kaikki.org](https://kaikki.org/) | CC BY-SA 4.0 | Dictionaries made from Wiktionary by its contributors. |

### Optional voice models

Installed into the same runtime, but used only by the voice models you turn
on in Settings > Voices (ADR 0038). Each model's weights are downloaded from
Hugging Face, at a pinned revision, only when you turn it on.

| Component | License | Notes |
|---|---|---|
| [Kitten TTS](https://github.com/KittenML/KittenTTS) (`kittenml` 0.9.9, installed without its dependencies) | Apache-2.0 | The Kitten TTS inference code. Its declared dependency `phonemizer` (GPL-3.0) is not installed: espeak-ng runs as a separate program, as for Kokoro. |
| [kitten-tts-2-mini](https://huggingface.co/KittenML/kitten-tts-2-mini) model weights and voices | Apache-2.0 | |
| [Zonos 3 Mini](https://huggingface.co/Zyphra/ZONOS3-Mini-hf) model weights and its model code (loaded with `trust_remote_code` from the pinned revision) | Apache-2.0 | The native voices in `engines/zonos/voices.npz` are Zonos 3's own output (`scripts/make-zonos-voices.py`). |
| [zyphra-textnorm](https://pypi.org/project/zyphra-textnorm/) 0.3.2 | MIT AND Apache-2.0 AND Unicode-3.0 | Zonos's text normalizer. |
| [VoxCPM](https://github.com/OpenBMB/VoxCPM) (`voxcpm` 2.0.3, installed without its dependencies) | Apache-2.0 | Only with a GPU. |
| [VoxCPM2](https://huggingface.co/openbmb/VoxCPM2) model weights | Apache-2.0 | The two narrator reference clips in `engines/voxcpm/voices/` are VoxCPM2's own output; the two British ones (`*_gb.flac`) are Kokoro's (Apache-2.0) voices Emma and George. |
| Voice samples (`apps/web/public/voice-samples/`) | Output of the models above | A sentence written for Kotoba, read by every voice of Kokoro, Kitten TTS, Zonos 3 and VoxCPM2 (`scripts/make-voice-samples.py`), so any voice can be heard before its model is downloaded. |
| [faster-whisper](https://github.com/SYSTRAN/faster-whisper) 1.2.1, [CTranslate2](https://github.com/OpenNMT/CTranslate2) | MIT, MIT | The word aligner that times the highlighting for Kitten, Zonos and VoxCPM2, and listening to audiobooks read by a person. |
| [faster-whisper-base](https://huggingface.co/Systran/faster-whisper-base) model (OpenAI Whisper base, converted) | MIT | Downloaded with the first voice model you turn on, or the first audiobook you add. |
| [faster-whisper-small](https://huggingface.co/Systran/faster-whisper-small) model (OpenAI Whisper small, converted) | MIT | Downloaded with the first audiobook you add without its ebook. |
| [PyAV](https://github.com/PyAV-Org/PyAV) (`av`) | BSD-3-Clause | Its wheel bundles FFmpeg's libraries (LGPL-2.1-or-later) as separate shared libraries. Pulled in by faster-whisper; Kotoba passes it audio in memory. |
| [python-soxr](https://github.com/dofuuz/python-soxr) | LGPL-2.1-or-later | Bundles libsoxr. Unmodified upstream wheel, imported in-process as a separate package (librosa's resampler); replaceable like num2words. |
| [librosa](https://github.com/librosa/librosa) | ISC | Used by VoxCPM. |
| [Numba](https://numba.pydata.org/), [llvmlite](https://github.com/numba/llvmlite) | BSD-2-Clause, BSD-2-Clause AND Apache-2.0 WITH LLVM-exception | librosa's dependencies; llvmlite's wheel bundles LLVM. |
| [SciPy](https://scipy.org/), [scikit-learn](https://scikit-learn.org/), joblib, threadpoolctl, pooch, lazy-loader, decorator | BSD-3-Clause (decorator BSD-2-Clause) | SciPy's wheel bundles OpenBLAS (BSD-3-Clause) and the gfortran runtime (GPL-3.0 with the GCC Runtime Library Exception). |
| [einops](https://github.com/arogozhnikov/einops), [platformdirs](https://github.com/tox-dev/platformdirs), [narwhals](https://github.com/narwhals-dev/narwhals) | MIT | |
| [regex](https://github.com/mrabarnett/mrab-regex), [safetensors](https://github.com/huggingface/safetensors), [msgpack](https://github.com/msgpack/msgpack-python) | Apache-2.0 AND CNRI-Python, Apache-2.0, Apache-2.0 | |

## Phone app

The Flutter and Dart packages in the Android app are listed
in `apps/mobile/pubspec.lock`, each under its own `LICENSE`. For reading
EPUBs it uses `html` (MIT) and its `csslib` (BSD-3-Clause), and `xml` with
`petitparser` (MIT). The pairing code is read with
[ZXing](https://github.com/zxing/zxing) `core` and AndroidX CameraX (both
Apache-2.0).

## Programs from your distribution

Installed by your package manager (the `.deb`, `.pacman` and AUR packages
depend on them; the AppImage asks you to install them). Kotoba runs each
as a separate program and exchanges data with it through command-line
arguments, files and standard input/output; none is linked into or loaded
by a Kotoba process.

| Component | License | Notes |
|---|---|---|
| [FFmpeg](https://ffmpeg.org/) | LGPL-2.1-or-later / GPL-2.0-or-later, depending on the distribution's build | Audio encoding and export. |
| [eSpeak NG](https://github.com/espeak-ng/espeak-ng) | GPL-3.0-or-later | Phonemes for words Kokoro's dictionary doesn't know, and for non-English text. No GPL Python packages (phonemizer, espeakng-loader) are used. |
| [Tesseract OCR](https://github.com/tesseract-ocr/tesseract) with its language data | Apache-2.0 | OCR for scanned PDF pages. |

## Programs bundled on Windows

The Windows installer ships the same three programs, as unmodified upstream
builds, in `resources\resources\tools\` (`scripts/fetch-windows-tools.sh`
pins the exact downloads; `tools\README.txt` lists them). As on Linux, each
of the three runs as a separate program and none is linked into or loaded by a Kotoba
process: shipping them alongside Kotoba is aggregation, and each keeps its
own license.

| Component | License | Source code |
|---|---|---|
| [FFmpeg](https://ffmpeg.org/) 8.1, [BtbN](https://github.com/BtbN/FFmpeg-Builds)'s `win64-lgpl-shared` build (`ffmpeg.exe`, `ffprobe.exe` and the `av*`/`sw*` DLLs) | LGPL-2.1-or-later (no GPL or non-free components in this build); `tools\ffmpeg\LICENSE.txt`. The DLLs statically include further libraries (libopus, LAME, and others) under their own LGPL-compatible licenses, as listed by the build scripts. | [git.ffmpeg.org/ffmpeg.git](https://git.ffmpeg.org/ffmpeg.git) at the commit in the file name; build scripts at [BtbN/FFmpeg-Builds](https://github.com/BtbN/FFmpeg-Builds). |
| [eSpeak NG](https://github.com/espeak-ng/espeak-ng) 1.52.0 (`espeak-ng.exe`, `libespeak-ng.dll`, `espeak-ng-data`), from its official Windows installer | GPL-3.0-or-later | [espeak-ng 1.52.0 source](https://github.com/espeak-ng/espeak-ng/archive/refs/tags/1.52.0.tar.gz). |
| [Tesseract OCR](https://github.com/tesseract-ocr/tesseract) 5.4.0 with English data, [UB Mannheim](https://github.com/UB-Mannheim/tesseract)'s Windows build (`tesseract.exe`, the DLLs it loads, `tessdata\eng.traineddata`, `osd.traineddata`), and [tessdata_fast](https://github.com/tesseract-ocr/tessdata_fast) 4.1.0 for the other languages | Apache-2.0; `tools\tesseract\LICENSE.txt`. Its DLLs: Leptonica (BSD-2-Clause), libarchive, libtiff, libjpeg, libpng, libwebp, OpenJPEG, giflib, zlib, zstd, lz4, xz, bzip2, libdeflate, Lerc, libb2, expat (permissive: BSD/MIT/zlib-style, CC0, Apache-2.0), OpenSSL's libcrypto (Apache-2.0), GNU libiconv (LGPL-2.1), and the MinGW-w64 runtime (libgcc/libstdc++: GPL-3.0 with the GCC Runtime Library Exception; winpthreads: MIT). | [tesseract-ocr/tesseract](https://github.com/tesseract-ocr/tesseract) 5.4.0; the build and its library versions at [UB-Mannheim/tesseract](https://github.com/UB-Mannheim/tesseract). |
| Microsoft Visual C++ 2015-2022 runtime 14.44 (`tools\vcruntime\`: `msvcp140*.dll`, `vcruntime140*.dll`, `vcomp140.dll`, `concrt140.dll`), from Microsoft's `vc_redist.x64.exe` | Microsoft's redistributable files, under the Visual Studio license terms' "Distributable Code" provisions. Unlike the programs above they are loaded by a process: the first run copies them next to the Python runtime's `python.exe`, whose C++ packages (torch) need them. They are not installed system-wide. | Not open source. |

## Not distributed

Nothing at present (the Qwen3-TTS engine, once in the source repository but
never part of the desktop app, was removed on 2026-10-28).
