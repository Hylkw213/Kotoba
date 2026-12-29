# Kotoba: an offline audiobook reader for your books and papers

[![CI](https://github.com/Hylkw213/Kotoba/actions/workflows/ci.yml/badge.svg)](https://github.com/Hylkw213/Kotoba/actions/workflows/ci.yml)
[![License: AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-blue)](LICENSE)
[![Latest release](https://img.shields.io/github/v/release/Hylkw213/Kotoba)](https://github.com/Hylkw213/Kotoba/releases)

Kotoba is an audiobook reader for your EPUBs and PDFs. Open a novel, a
report or a scientific paper and press play: a natural-sounding
text-to-speech (TTS) voice reads it to you, with the spoken text highlighted
as it plays. Or turn a whole book into an audiobook: M4B with chapters, or
MP3.

It runs 100% offline, powered by [Kokoro](https://github.com/hexgrad/kokoro)
TTS on your own computer. It's a local alternative to cloud readers like
Speechify: no account, no subscription, and your books never leave your own
devices. The desktop app runs on Linux (CPU, or an AMD GPU when you have a
supported one) and Windows (CPU only), and the
[Android companion](apps/mobile/README.md) takes your books and audiobooks
with you.

**[Download for Linux or Windows](https://github.com/Hylkw213/Kotoba/releases/latest)**
· [Install steps](#install) · [User guide](docs/user-guide.md)

![Opening a book from the library and pressing play: the sentence being read is highlighted and the spoken word underlined as it reads](docs/images/demo.gif)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/reader-dark.png">
  <img alt="The reader playing Alice's Adventures in Wonderland, with the sentence being read highlighted and the spoken word underlined" src="docs/images/reader-light.png">
</picture>

<table>
<tr>
<td>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/library-dark.png">
  <img alt="The library: a folder of EPUBs with their covers, and a Continue row" src="docs/images/library-light.png">
</picture>

</td>
<td>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/listen-dark.png">
  <img alt="Listen mode: the book cover with the player bar" src="docs/images/listen-light.png">
</picture>

</td>
</tr>
</table>

## Features

- **PDF, EPUB, MOBI, Word, text and Markdown** import, with text cleanup (headers, footers, footnotes,
  captions, tables, front matter) and chapter detection.
- **OCR for scanned PDFs** (Tesseract).
- **Read-along highlighting**: the current sentence is highlighted while it
  is spoken, using word-level timings from the engine.
- **Streaming playback**: audio starts with the first segments and plays
  while the rest is still being generated. Speed control, keyboard shortcuts,
  and OS media keys / MPRIS.
- **Per-document skip toggles** for captions, footnotes, tables and front
  matter, plus built-in proper-name pronunciation fixes.
- **EPUB or PDF to audiobook**: export a whole book as M4B (with chapters)
  or MP3.
- **Library folder**: point Kotoba at a folder of PDFs, EPUBs and MOBIs and
  it imports them.
- **Learn a language**: a book with its translation beside it, matched
  sentence by sentence; click a word to look it up offline and save it,
  export your words to Anki, and listen with a pause or a repeat after each
  sentence.
- **Four voice models**: Kokoro by default; Kitten TTS, Zonos 3 or (with
  a graphics card) VoxCPM2 for more languages (Dutch and German among
  them) or more natural voices. When you prepare a book you pick the
  model, seeing how long each would take, and download it right there.
- **Offline after first run**: the only network use is downloading the
  runtime, and each voice model, dictionary and language model once. Kotoba looks for a new version only
  when you press **Check for updates** in Settings, or once a week if you
  turn that on (it's off by default).
- **AMD ROCm GPU optional**: used automatically when present, with a CPU
  fallback and GPU-sharing modes for when you game on the same card.
- **NVIDIA GPU: experimental, untested.** See below.

## Project status

Stable since 1.0. Linux is the main platform. The Windows app is new and
**still in testing**: expect rough edges, and please
[report what breaks](https://github.com/Hylkw213/Kotoba/issues). Windows
runs on the CPU only, with Kokoro as its only voice model.

## Install

Kotoba is a desktop app: install it, open it, close the window and
everything stops. No terminal, no background processes, no tray icon, no
Docker. Get it from the
[latest release](https://github.com/Hylkw213/Kotoba/releases/latest):

| System | Download |
|---|---|
| Linux, any distro | `Kotoba-<version>-x86_64.AppImage` |
| Debian / Ubuntu | `Kotoba-<version>-x86_64.deb` |
| Windows 10/11 (64-bit) | `Kotoba-<version>-windows-x64-setup.exe` |

### Linux (AppImage)

1. Install the programs Kotoba uses from your distribution: ffmpeg,
   espeak-ng, tesseract with its English data, and FUSE 2, which the
   AppImage needs to start.

   ```sh
   # Debian / Ubuntu
   sudo apt install ffmpeg espeak-ng tesseract-ocr tesseract-ocr-eng libfuse2
   # Fedora
   sudo dnf install ffmpeg-free espeak-ng tesseract tesseract-langpack-eng fuse fuse-libs
   # Arch
   sudo pacman -S ffmpeg espeak-ng tesseract tesseract-data-eng fuse2
   ```

   If one is missing, Kotoba tells you at startup and shows the command
   for your distribution. It can't do that for FUSE: without it the
   AppImage doesn't open at all, and a terminal shows
   `error loading libfuse.so.2`.

   Scanned books in another language need Tesseract's data for it too, for
   example `tesseract-ocr-deu` (Debian / Ubuntu), `tesseract-langpack-deu`
   (Fedora) or `tesseract-data-deu` (Arch) for German. Without it they are
   read as if they were English, with many mistakes. The Windows installer
   and the `.deb` bring these along.
2. Make the AppImage executable and run it:

   ```sh
   chmod +x Kotoba-*-x86_64.AppImage
   ./Kotoba-*-x86_64.AppImage
   ```

   (Or right-click it in your file manager, Properties > allow executing
   as a program, and double-click it.)

On Debian or Ubuntu you can install the `.deb` instead
(`sudo apt install ./Kotoba-*-x86_64.deb`): it pulls in the programs
above and adds **Kotoba** to your app launcher.

**First launch** downloads Kotoba's Python runtime into
`~/.local/share/kotoba/runtime`: about 0.6 GB on disk. It takes a few minutes on
a typical connection; after that it starts in seconds, offline. No folder with
books yet? Kotoba can make one for you.

**With a graphics card**, Kotoba starts on the CPU too. The next time you open it,
it offers to download what the card needs while you go on reading, and uses the
card from the start after that. For an AMD GPU that is about 8 GB on disk (most of
it the ROCm libraries; GPU code for AMD chips your computer doesn't have is
deleted after the download).

**Updating**: download the new AppImage (or install the new `.deb`) over
the old one. Your library and settings live outside the app, so they
survive updates and reinstalls.

### Windows (CPU only)

> **Still in testing.** The Windows app is new and has seen far less use
> than the Linux one. It works on the machines it was tested on, but expect
> rough edges; please [open an issue](https://github.com/Hylkw213/Kotoba/issues)
> if something breaks.

1. Download `Kotoba-<version>-windows-x64-setup.exe` and run it. It
   installs for your user only, with no admin prompt.
2. **The installer isn't code-signed yet**, so Windows SmartScreen says
   it "protected your PC": click **More info**, then **Run anyway**.
3. Open **Kotoba** from the Start menu.

Nothing else to install: ffmpeg, espeak-ng and tesseract come with the
installer and are only used by Kotoba.

- It runs on the **CPU only**; no GPU support on Windows yet. Preparing a
  book is slower than on a Linux machine with a GPU, but playback can start
  while the rest is still being prepared.
- First launch downloads the Python runtime (about 0.6 GB on disk) into
  `%LOCALAPPDATA%\Kotoba`, which also holds the library, models and logs
  (`%LOCALAPPDATA%\Kotoba\logs`). Uninstalling asks whether to delete it;
  the default keeps it. To update, run the new installer over the old one.
- Tested on Windows 11 24H2. Design notes: ADR 0037 and
  [docs/windows-desktop-plan.md](docs/windows-desktop-plan.md).

### Newer builds and building from source

The [releases page](https://github.com/Hylkw213/Kotoba/releases) also has
**test builds**, marked *Pre-release*: Linux and Windows packages of what's
coming next, made every night something changed (less tested than a version
release). The app offers them too, once you turn on Settings > General >
Updates > Advanced > **Show test builds**. To build Kotoba yourself, see
[docs/development.md](docs/development.md#build-and-install-the-app-from-a-clone-arch).
GPU setup is in [docs/configuration.md](docs/configuration.md).

### NVIDIA GPUs: untested

Kotoba can run on NVIDIA cards (CUDA), but **this has never been tested on
real NVIDIA hardware**: the maintainer only has an AMD card. It is built
the same way as the AMD support and the code paths are covered by unit
tests, but nobody has confirmed that a book is actually prepared on an
NVIDIA GPU. Expect rough edges.

- It's offered from the second start on when the proprietary NVIDIA driver is loaded
  (`/proc/driver/nvidia/version` exists). The open-source `nouveau`
  driver isn't supported; Kotoba runs on the CPU there.
- Saying yes downloads a CUDA runtime of several GB, while you go on reading.
- If it doesn't work, switch Settings > Performance > "Speech engine runs
  on" to CPU, or start Kotoba with `KOTOBA_FLAVOR=cpu
  kotoba-audiobooks` (or the AppImage) to run it on the CPU, and please
  [open an issue](https://github.com/Hylkw213/Kotoba/issues) with your card,
  driver version (`nvidia-smi`) and the logs from
  `~/.local/share/kotoba/logs/`. A report that it *does* work is just as
  useful.

## Quick start

1. Open **Kotoba** (the AppImage, your app launcher, or the Start menu on
   Windows) and wait for the first-run setup.
2. Drop a book or document onto the window (or set a library folder in Settings).
3. When extraction finishes, open the book and press play. The first
   playback downloads the Kokoro voice model (about 0.3 GB) and loads it,
   which takes under a minute.
4. Follow along with the highlighted sentence; `Space` plays/pauses, the
   arrow keys move by sentence.
5. Use the Download button to export an M4B or MP3.

## Documentation

- [docs/README.md](docs/README.md): index of all documentation
- [User guide](docs/user-guide.md): reader, playback, export, library
- [Configuration](docs/configuration.md): GPU, `.env`, models, data locations
- [Troubleshooting](docs/troubleshooting.md)
- [Development](docs/development.md): running from source, tests, layout
- [Desktop app notes](apps/desktop/README.md) and
  [phone companion](apps/mobile/README.md)
- [Architecture](docs/architecture/README.md): C4 model and decision records

## Contributing

Issues and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md),
[SECURITY.md](SECURITY.md) and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).
Start with [docs/development.md](docs/development.md).

## Your books

Kotoba is for books you have the right to read: your own DRM-free PDFs,
EPUBs and MOBIs, or public-domain texts. It does not remove DRM and cannot open
DRM-protected files. The audio it makes stays on your machine (and your
phone, if you pair one); sharing audiobooks made from copyrighted books
may infringe their authors' and publishers' rights.

## License

Kotoba is licensed under the [GNU Affero General Public License v3.0 or
later](LICENSE) (`AGPL-3.0-or-later`). You are free to use, modify, share and
even sell it, but anyone who distributes Kotoba, or runs a modified version
as a network service, must publish their full source under the AGPL too. See
[ADR 34](docs/architecture/decisions/0034-relicense-agpl.md) for why.

Copyright (C) 2026 gurb and contributors.

The third-party components Kotoba bundles or installs keep their own
licenses, listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). The
model weights and voices (Kokoro-82M, and the optional Kitten TTS 2,
Zonos 3 and VoxCPM2) are Apache-2.0 and are downloaded from Hugging Face
on first use; they are not covered by Kotoba's license.
The sample documents in `samples/` (test fixtures) carry their own terms,
listed in [samples/README.md](samples/README.md).

## Acknowledgements

Kotoba builds on [Kokoro](https://github.com/hexgrad/kokoro) and
[Kokoro-82M](https://huggingface.co/hexgrad/Kokoro-82M),
[Kitten TTS](https://github.com/KittenML/KittenTTS),
[Zonos](https://huggingface.co/Zyphra/ZONOS3-Mini-hf) and
[VoxCPM](https://github.com/OpenBMB/VoxCPM) (TTS),
[faster-whisper](https://github.com/SYSTRAN/faster-whisper) (word timings),
[misaki](https://github.com/hexgrad/misaki) and eSpeak NG (phonemes),
[PyTorch](https://pytorch.org/),
[pypdfium2](https://github.com/pypdfium2-team/pypdfium2) and PDFium,
[Tesseract](https://github.com/tesseract-ocr/tesseract),
[wtpsplit-lite](https://github.com/superlinear-ai/wtpsplit-lite) (sentence
splitting), the [CMU Pronouncing Dictionary](http://www.speech.cs.cmu.edu/cgi-bin/cmudict),
[FastAPI](https://github.com/fastapi/fastapi),
[Electron](https://www.electronjs.org/), [React](https://react.dev/),
[uv](https://github.com/astral-sh/uv) and ffmpeg. See
THIRD_PARTY_NOTICES.md for the full list.
