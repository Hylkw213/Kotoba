# Windows desktop app: status and next steps

Companion to ADR 37 (`docs/architecture/decisions/0037-windows-desktop-cpu.md`),
which records the design. This file tracks what has been verified and what
is still open.

## Status (2026-12-03): CPU build works

Built on Linux with `scripts/build-windows-app.sh` and tested on a clean
Windows 11 24H2 VM, driven through the GUI like a user:

| Step | Result |
|---|---|
| Installer (NSIS, per user) | SmartScreen "Run anyway" (unsigned), no admin prompt, Start menu + desktop shortcut |
| First launch, programs missing | splash shows a one-line `winget` command with Copy; Retry finds the programs without restarting the app |
| First-run runtime | uv builds the CPU venv in about a minute |
| PDF upload | extraction (spawn process pool) works; title, chapters, clean text |
| Playback | Kokoro on CPU, ffmpeg encoding, sentence + word highlighting |
| Scanned PDF | OCR with tesseract works |
| Close window | api + engine gone, ports closed, pid file removed |
| Reopen | under 25 s, library and reading position kept |
| Reinstall over it | installer detects the old install and upgrades in place |

Bugs found in the VM and fixed:

- **winget refused to install.** The msstore source failed with a
  certificate error on a fresh Windows image, and winget then refuses to
  pick a source at all. The hint now uses `--source winget` plus the
  agreement flags (`src/hostdeps.js`).
- **ffmpeg not found after installing.** winget's portable ffmpeg goes on
  the *user* PATH in the registry, which an already-running app doesn't
  see. On Windows the app reads machine + user PATH from the registry on
  every start/Retry (`hostdeps.registryPath`).

A stress/security pass in the same VM (2026-12-03) found and fixed:

- **espeak-ng phonemes mangled.** Text and the `--tie=` U+0361 flag went
  through `argv`, i.e. the ANSI code page: every affricate became
  `t?ʃ`, and text outside cp1252 (Hindi) came back empty. The text now
  goes on stdin as UTF-8 and the tie is a bare `--tie`
  (`engines/kokoro/espeak_cli.py`); output matches Linux.
- **Hindi picked an MBROLA voice.** The Windows eSpeak NG installer lists
  MBROLA voices (without MBROLA) that outrank the real Hindi voice;
  `_voice_table` now skips `mb/` voices.
- **OCR failed for non-Latin-1 user names** (Łukasz, Пётр, 山田):
  pytesseract passes temp-file paths under `%TEMP%` in `argv`. OCR now
  pipes the image through `tesseract stdin stdout`
  (`packages/textpipe/textpipe/tesseract.py`), with identical output.
- **The winget hint failed in Command Prompt** (`;` only works in
  PowerShell). It is now one `winget install` with several package ids.
- **Two exports of one book at once** failed one with a UNIQUE error
  (`audio_store.set_status` read-then-insert race; not Windows specific).
  It is now one upsert.

Then the rest of that pass's findings:

- **Port pick race.** The app picked a free port and python bound it
  seconds later, leaving it free for another program to take (and receive
  the token). Not exploitable in the VM, but now the api and engine bind
  port 0 themselves, first thing, with `SO_EXCLUSIVEADDRUSE`, and report
  the port (`common/listen.py`, `app/serve.py`, `src/procs.js`).
- **Library scan.** `rglob` followed NTFS junctions, so a junction loop
  listed each book once per level (sync would import duplicates); and with
  Windows' default `LongPathsEnabled=0` books past 260 characters were
  invisible. The scan now skips junctions like symlinked folders and uses
  `\\?\` paths on Windows (`library_scan.py`).
- **Export files left behind.** Windows can't delete an open file, so an
  export deleted mid-download stayed on disk; and `taskkill /F` mid-encode
  leaves a partial one. The trash-purge loop now sweeps export files no job
  references, once an hour old (`export.sweep_orphan_exports`).
- Smaller: `/docs`, `/redoc` and `/openapi.json` need the token; an upload
  named `a:b.pdf` is titled "a:b", not "b"; the uninstaller asks whether
  to delete `%LOCALAPPDATA%\Kotoba` (default: keep; never on upgrade;
  `build/installer.nsh`); phone pairing keys moved from the roaming
  `%APPDATA%` to `%LOCALAPPDATA%\Kotoba\phone` (moved over once).

Security checks that held: without the token every path but health is
401 (`//api`, `/API`, `%2F`, backslash and drive-letter variants
included); a bound port can't be taken over with `SO_REUSEADDR`, even by
the same user; a second, non-admin Windows user can't read Kotoba's
process command lines or profile, and can't predict its ports; no token in
logs; `kotoba://` isn't registered with Windows. Hard-killing `Kotoba.exe`
or one python process leaves no orphans (job objects); 80 synth calls kept
the engine at ~2.1 GB.

Harmless things noticed: the Hugging Face "symlinks" warning (Windows
copies model files instead); file sizes in directory listings lag while
another process has the file open (an empty-looking `api.log` isn't empty).

### Second pass on the CI-built installer (2026-12-03)

The first pass used installers built on the laptop, which copy the working
tree. Repeating it on the installer CI builds found:

- **Synthesis failed on names** (500 from the engine): the root `data/`
  gitignore also hid `engines/kokoro/data/cmudict.dict`, so CI builds (Linux
  too) shipped without it. Committed now; the desktop build refuses to
  assemble without it.
- **First start could fail with `EPERM ... runtime\cache`**: deleting uv's
  cache right after install hit a file Windows still held (most likely
  Defender). The cleanup is best effort now, retried, and runs every start.
- **A UNC library folder (`\\server\share`) made Windows connect to that
  server** (SMB, so NTLM) before the "inside home" check refused it:
  `Path.resolve()` opens the path. Refused up front now; library book ids
  with a Windows anchor likewise. Only the user can set the path (the phone
  allowlist has no settings route), so low severity.
- **Download file names lost every non-ASCII letter** ("Łódź 山田" became
  `_d_ __`). Only characters Windows forbids are replaced now, plus a `_`
  before device names like `CON`.

Held: XXE and billion-laughs EPUBs (no `win.ini` contents in title or
text), zip slip (nothing written outside), a 1.5 GB zip bomb (refused by
size), hostile upload names (`CON`, UNC, `..\`, NUL, ADS); `\`/`%5c`/drive/
UNC traversal in both the api's static route and the `kotoba://` scheme;
token checks on every api/engine path variant, Host and Origin checks;
a second non-admin user can't read command lines or the profile and can't
take the ports (`SO_EXCLUSIVEADDRUSE`, same user included); no token on
disk or in `argv`; data and install folders are user-only. Single instance
holds; killing `Kotoba.exe` leaves no python behind; a dead engine shows
"stopped unexpectedly" and Retry restarts both cleanly; reopening after a
crash works. Uninstall with "delete data" removes everything. 240 synth
calls kept the engine at 2.6-2.8 GB, flat. Non-Latin titles survive into
M4B and MP3 tags (ffmpeg via `argv` is fine, unlike espeak). Earlier fixes
re-checked: junction loop and >260-char paths in the library scan, OCR
under non-Latin-1 `%TEMP%`, espeak via stdin (Hindi, Czech, Russian).

Noticed, not fixed: every api start retries cover extraction for books
whose extraction failed, logging a traceback each time.

## Open items

- **Bundled host programs: done.** The installer now
  ships ffmpeg (LGPL build), espeak-ng and tesseract
  (`scripts/fetch-windows-tools.sh`, ADR 37), so there's no winget step and
  no UAC prompt (installer 125 -> 214 MB). Verified 2026-12-03 in the VM
  with a laptop build, upgraded over the previous install: with no other
  copy anywhere on `C:`, the app starts with no "missing programs" screen;
  synthesis, OCR of `samples/scanned.pdf`, and M4B (AAC, chapters) + MP3
  export all work; every ffmpeg/ffprobe/tesseract the api and engine
  start is the bundled one; their environment has the bundled dirs first
  and `ESPEAK_DATA_PATH`/`TESSDATA_PREFIX` set. Bundled espeak-ng with that
  variable gives output byte-identical to Linux for English, Hindi and
  Czech; *without* it, it prints nothing (it would use an installed eSpeak
  NG's registry path, or find no data), so the variable is required. With
  the winget versions installed again, ours still win (PATH order, and
  `ESPEAK_DATA_PATH` beats eSpeak NG's `HKLM\Software\eSpeak NG` key).
  Repeated with the CI-built installer from the `latest-build` release
  (752fb83, winget versions also installed): all three tools and their
  data and `cmudict.dict` present; fresh first-run runtime in about a
  minute (splash says "about 1 GB"); OCR, synthesis and M4B export work;
  every tool process the api and engine start is the bundled one,
  espeak-ng included; Settings > Performance shows the Windows CPU-only
  text. Still GPU-worded on Windows: that page's heading ("How much of your
  GPU and video memory...") and "Engines per book".
- **Latest build link.** A manual run of the Package workflow on main
  (`gh workflow run package.yml`) refreshes the `latest-build`
  pre-release (`.github/workflows/package.yml`), with fixed file names, so
  `releases/download/latest-build/Kotoba-windows-x64-setup.exe` always gets
  the newest installer. Works (first published at 752fb83), but the repo
  is private, so the link 404s for anyone not logged in with access until
  it's public.
- **Code signing (#64): the build is ready, the certificate isn't there yet.**
  Signing goes through [SignPath Foundation](https://signpath.org), which is
  free for open source and signs with its own certificate, so Windows shows
  "SignPath Foundation" as the publisher. A certificate file in the CI secrets
  isn't possible any more: the keys have to stay in the issuer's hardware.
  Also looked at: Certum's open source certificate (a phone code for every
  login, so not from CI) and Azure Artifact Signing (not open to individuals
  everywhere). SmartScreen may go on warning for a while after the first
  signed release, until the file or publisher has built up reputation.

  Only the installer is signed, not `Kotoba.exe` inside it. SmartScreen looks
  at the file that was downloaded, and signing both would take two approvals
  per release.

  To turn it on:
  1. Apply at <https://signpath.org/apply>. They want a project with some
     verifiable reputation and may say no. Mention that the installer includes
     Microsoft's C++ runtime DLLs: their terms allow no proprietary parts
     except system libraries, so ask whether these count.
  2. In SignPath: connect the predefined trusted build system "GitHub.com" to
     a project with the slug `Kotoba`, with a signing policy `release-signing`
     and this as the default artifact configuration:

     ```xml
     <artifact-configuration xmlns="http://signpath.io/artifact-configuration/v1">
       <zip-file>
         <pe-file path="Kotoba-*-windows-x64-setup.exe" product-name="Kotoba">
           <authenticode-sign/>
         </pe-file>
       </zip-file>
     </artifact-configuration>
     ```

     If SignPath gives the project other slugs, change them in
     `.github/workflows/package.yml` (job `sign-windows`).
  3. Make an API token for a user who may submit requests, and store it as a
     secret of the `release` environment:
     `gh secret set SIGNPATH_API_TOKEN --env release`.
  4. Last, because this switches it on:
     `gh variable set SIGNPATH_ORGANIZATION_ID --body <id>`.
  5. At the next release, approve the request at SignPath within 5.5 hours of
     the build. Otherwise re-run the failed job within a day. Then check the
     installer on Windows, and remove the "not signed" notes from the README,
     `apps/desktop/README.md` and `docs/code-signing-policy.md`.
- **Lock freshness.** `lock-desktop-runtime.sh --check` fails whenever an
  upstream patch release lands (fastapi 0.165.0 -> 0.165.1, later
  smart-open 10.0.1 -> 10.0.2); regenerate right before tagging a release.
- **Graceful stop: done.** Windows has no SIGTERM, so on close the desktop
  app first asks the api to exit (`POST /api/shutdown`, token-guarded, only
  there when the api has a launch token): uvicorn shuts down as on Ctrl+C,
  running the lifespan's cleanup. Whatever is still running after the grace
  period (the engines, or an api that didn't exit) gets `taskkill /F` as
  before. Seen working in a Windows 11 ARM VM (2026-12-05): closing the
  window mid-extraction left no Kotoba or Python process behind.
- **Fresh-Windows fixes (2026-12-05), found on a clean Windows 11 ARM VM.** Torch failed to load (`c10.dll`, WinError 126:
  "Microsoft Visual C++ Redistributable is not installed"): a fresh
  Windows has no `msvcp140.dll`/`vcomp140.dll`. The installer now ships
  them from Microsoft's `vc_redist.x64.exe`
  (`scripts/extract-vcredist.py`), and the first run copies them next to
  the runtime's `python.exe` (`installVcRuntime` in `src/runtime.js`).
  The x64 VM worked without this because it already has the
  redistributable in `System32`. There, a fresh first run with this build
  took about 3 minutes, put the 10 DLLs next to `python.exe`, and reached
  the library with no errors. That shows nothing breaks on x64, not that
  the fix is needed there. And the NLTK download failed with
  `CERTIFICATE_VERIFY_FAILED`, because Windows fills its root store on
  demand, so `PREFETCH_PY` now sets `SSL_CERT_FILE` to certifi's bundle.
- **Windows on ARM: tried and dropped (2026-12-05).** A native arm64
  installer worked in an emulated (QEMU TCG) Windows 11 ARM VM: install,
  first run, Library, upload, clean close. But emulation made it too slow
  to test further (a small PDF's extraction ran for hours), and the effort
  now goes to x64. What it needed, if it comes back:
  - a separate `aarch64-pc-windows-msvc` lock without torchaudio, which
    has no win_arm64 wheel and nothing imports;
  - asking uv for `cpython-3.12-windows-aarch64-none`, because otherwise
    it picks an emulated x64 Python and installs the lock's x64 wheels;
  - arm64 uv, ffmpeg and vc_redist (whose `vcruntime140_1.dll` is x64,
    so skip it);
  - x64 espeak-ng and tesseract under emulation, so Windows 11 only.

## GPU on Windows: options

ROCm as used on Linux (the `rocm6.4` wheels from download.pytorch.org,
`/dev/kfd` detection) is Linux only. Options, best first:

1. **AMD: ROCm on Windows (preview).** AMD publishes preview PyTorch wheels
   for Windows (built by its "TheRock" project) from its own package index,
   for recent cards only: RX 7000 (gfx1100, e.g. RX 7900 XT/XTX), RX 9000,
   Ryzen AI Max. Needs a recent Adrenalin driver. Would be a new flavor:
   a Windows lock file from AMD's index, detection (e.g. via the driver or
   `hipInfo`), and `ENGINE_DEVICE=cuda` as on Linux. Check the current
   state before starting; this was a moving target in 2025.
2. **Any vendor: ONNX Runtime + DirectML.** Kokoro has ONNX builds; ONNX
   Runtime's DirectML provider runs on any DirectX 12 GPU (AMD, NVIDIA,
   Intel). A second engine backend rather than another torch wheel, so
   more work, but one path covers everything. (`torch-directml` exists but
   is barely maintained.)
3. **NVIDIA: CUDA.** PyTorch's CUDA wheels work on Windows. Needs a
   `requirements-cuda-windows.txt` (`--torch-backend cu128`,
   `--python-platform x86_64-pc-windows-msvc`) and detection
   (`nvidia-smi.exe`); the Linux CUDA flavor has the rest.

## Testing GPU on Windows in a VM

A VM only sees a GPU through PCI passthrough (VFIO). The host must give the
card up completely, so the host needs a second display adapter: the CPU's
integrated graphics (enable it in the BIOS, move the monitor cable to the
motherboard) or a second, cheap GPU. Passing through the only GPU means the
host runs headless while the VM runs, and some cards (RDNA3 among them)
don't always rebind to the host driver afterwards without a reboot.
