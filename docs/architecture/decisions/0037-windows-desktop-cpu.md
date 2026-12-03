# 37. A Windows desktop app: CPU only, loopback ports with the launch token

Date: 2026-12-03

## Status

Accepted. Extends ADR 28 (native runtime) to Windows. Verified state,
open items and GPU options: `docs/windows-desktop-plan.md`. On Windows it
replaces ADR 30's unix sockets with ADR 29's token-guarded loopback ports;
Linux is unchanged.

## Context

The desktop app was Linux only. Since ADR 28 nothing in it needs Docker, so
a Windows build is mostly a matter of the places where it assumed Linux:

- **Unix sockets (ADR 30).** Windows has AF_UNIX, but CPython has no
  `socket.AF_UNIX` there, so uvicorn can't serve on one and httpx can't
  connect to one. Named pipes aren't supported by uvicorn or httpx either.
- **Process groups and signals.** `kill(-pid, SIGTERM)` doesn't exist on
  Windows, and neither does `/proc` (used to check a stale pid is ours).
- **Host programs.** ffmpeg, espeak-ng and tesseract come from the distro on
  Linux. Windows has no distro.
- **Wheels.** The lock files pin manylinux wheels.
- **GPU.** The ROCm wheels are Linux only. CUDA would work on Windows, but
  nobody can test it yet.

## Decision

- **Endpoints.** On Windows the api (`python -m app.serve`) and the engine
  (`ENGINE_PORT=0`) listen on loopback ports they bind themselves, first
  thing, with `SO_EXCLUSIVEADDRUSE`, and report on stdout
  (`KOTOBA_LISTENING port=N`; `engines/common/listen.py`). The app reads
  the port from there (`src/procs.js`) and starts the api only once the
  engine has reported its port. (Picking the ports in the app and handing
  them over left each one unbound for seconds, long enough for another
  local program to take it and receive the token.) The renderer still
  only sees `kotoba://app`; the main process proxies to the port with the
  launch token. The api's and engine's ADR 29 guards do the rest: every
  request except health needs the per-launch token, `Host` must be
  loopback or `kotoba`, and cross-site `Origin`/`Sec-Fetch-Site` is refused.
  Every node:http caller takes an endpoint (socket path or `{host, port}`)
  through `connectOpts()`, so the Linux path is untouched.
- **Processes.** Spawned undetached with `windowsHide` (a detached child
  gets its own console window on Windows), stopped with `taskkill /T /F`,
  which is a hard stop: SQLite is transactional and interrupted jobs are
  resumed at the next start, as after a crash. A stale pid is only killed if
  its WMI command line names our venv.
- **Paths.** Everything under `%LOCALAPPDATA%\Kotoba` (data, models,
  runtime, logs, cover cache): per-user, not roaming. The venv's python is
  `Scripts\python.exe`, uv is `bin\uv.exe`.
- **Host programs.** Bundled (since 2026-12-03): the installer ships
  unmodified upstream Windows builds of ffmpeg (BtbN's LGPL build),
  espeak-ng 1.52.0 and tesseract 5.4.0 with English data in
  `resources\resources\tools`, pinned by URL and checksum in
  `scripts/fetch-windows-tools.sh` (which also leaves out tesseract's
  training tools and their DLLs). The app puts those folders first on the
  PATH it searches and hands to the api and engine, and sets
  `ESPEAK_DATA_PATH` and `TESSDATA_PREFIX` to their data
  (`src/hostdeps.js`, `bundledTools`). They run as separate programs, as on
  Linux, so their licenses don't reach Kotoba's (THIRD_PARTY_NOTICES.md).
  A build without them (dev mode) falls back to the user's own: the app
  checks at start and shows one `winget install` command for the missing
  programs (Gyan.FFmpeg, eSpeak-NG.eSpeak-NG, UB-Mannheim.TesseractOCR).
  Two of those installers don't touch PATH, so the app also adds their
  install dirs.
- **Runtime.** `requirements-cpu-windows.txt`, resolved for
  `x86_64-pc-windows-msvc` from the same inputs as the Linux locks
  (`scripts/lock-desktop-runtime.sh`). Windows always gets the CPU flavor.
- **Package.** A per-user NSIS installer (no admin prompt), built on Linux
  with electron-builder and wine (`scripts/build-windows-app.sh`). Unsigned
  for now, so SmartScreen warns on first run.

## Consequences

- On Windows any local process can connect to the two ports, which ADR 30
  removed on Linux. Without the token (only in the app's memory and its
  children's environment) it gets 401 from everything but health.
- Closing the app stops the api without its graceful shutdown.
- Users install three programs with winget before the first start; bundling
  them in the installer is the obvious next step.
- GPU on Windows (CUDA) needs a Windows CUDA lock file, detection, and
  hardware to test on.
