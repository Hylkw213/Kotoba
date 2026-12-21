## Deployment and operations

Kotoba ships as an Electron desktop app for Linux and Windows (ADR 25, 28
and 37): one machine, no Docker.

![](embed:DesktopDeployment)

On first run the app builds a Python runtime with the bundled `uv`. It starts
the api and the engines as native processes when the window opens and stops
them when it closes: no background process, no tray icon, nothing started at
login.

| | Linux | Windows |
|---|---|---|
| Runs on | GPU (ROCm) if `/dev/kfd` is there, otherwise CPU | CPU |
| Voice models | all four (VoxCPM2 needs the GPU) | Kokoro |
| Api and engines listen on | unix sockets | loopback ports, with the launch token |
| ffmpeg, espeak-ng, tesseract | from the distro | in the installer |
| Data | `~/.local/share/kotoba` | `%LOCALAPPDATA%\Kotoba` |
| Packages | AppImage, deb, pacman, tar.gz, AUR (ADR 27) | per-user installer, not signed yet |

The repo route (`just up`, Docker Compose, images built locally) is for
development. It starts Kokoro; the other engines are in the `voice-models`
profile.

### Development

![](embed:DevelopmentDeployment)

Everything runs on the laptop, in short segments while iterating. The full
`just test` takes under a minute there. `arch-server` (GPU) is used on
purpose: `just remote <recipe>` for a run on the GPU, and to build the Linux
packages (`scripts/release-app.sh`). The Windows installer is built on Linux
too (`scripts/build-windows-app.sh`). There are no release images (ADR 28).

### Tests

- `just test` — textpipe, API and web suites.
- `just types` — type checks and lint for the Python code and the desktop app.
- `just chaos` — the same parts under faults, races and broken files.
- `just contract [url]` — the engine HTTP contract, against any engine.
- `just smoke` — compose up, upload, extract, synthesize, `ffprobe` the
  result, clean up.
- `just e2e` — Playwright against a running stack.
- `just prune` — reclaims orphaned docs, stale audio and old exports;
  dry-run by default.

A green run with a large skip count is not a full run: ffmpeg-dependent
tests skip rather than fail when ffmpeg is missing.
