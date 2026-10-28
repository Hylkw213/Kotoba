## Deployment and operations

Kotoba ships as an Electron desktop app (ADR 25, amended by ADR 28): one
machine, no Docker. `apps/desktop` builds a Python runtime with the
bundled `uv` on first run (CPU or ROCm flavor depending on whether
`/dev/kfd` is present) and starts the api and the Kokoro engine as native
processes when the window opens, stopping them when it closes — no
background process, no tray icon, nothing started at login. Data lives per
user, outside any repo checkout, at `~/.local/share/kotoba/data` and
`~/.local/share/kotoba/models`. The repo route (`just up`, the Docker
Compose stack, building images locally) still works for development and
for engines beyond Kokoro.

![](embed:DevelopmentDeployment)

Everything runs on the laptop, in short segments (the full api suite
takes 10+ minutes on CPU). `arch-server` (GPU) is used on purpose, via
`just remote <recipe>`, for the full suite and for building the desktop
app packages (ADR 21 is superseded).
Package builds use `scripts/release-app.sh`. Since ADR 28 there are no release images: the
app builds its Python runtime natively on first run.

### Tests

- `just test` — textpipe, API and web suites (slow on the laptop; run segments).
- `just contract [url]` — the engine HTTP contract, against any engine.
- `just smoke` — compose up, upload, extract, synthesize, `ffprobe` the
  result, clean up.
- `just e2e` — Playwright against a running stack.
- `just prune` — reclaims orphaned docs, stale audio and old exports;
  dry-run by default.

A green run with a large skip count is not a full run: ffmpeg-dependent
tests skip rather than fail when ffmpeg is missing.
