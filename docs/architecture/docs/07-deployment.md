## Deployment and operations

Kotoba ships as an Electron desktop app (ADR 25): one machine, Docker
Compose driven by the app itself rather than by hand. `apps/desktop` pulls
prebuilt `linux/amd64` images from GHCR (an API image and a Kokoro image,
CPU or ROCm depending on whether `/dev/kfd` is present) and brings the
stack up when the window opens, down when it closes — no background
process, no tray icon, nothing started at login. Data lives per user,
outside any repo checkout, at `~/.local/share/kotoba/data` and
`~/.local/share/kotoba/models`. The repo route (`just up`, building images
locally) still works for development and for engines beyond Kokoro.

![](embed:DevelopmentDeployment)

The laptop is an editor: no GPU, and the api suite takes 10+ minutes
there. Test and contract/smoke/e2e runs happen on `arch-server` instead
(ADR 21, now build/test only) — the separation is enforced by tooling
rather than discipline: test recipes redirect themselves to the server,
and a `PreToolUse` hook blocks bare test and compose commands locally.
`arch-server` is also where the desktop app packages are built
(`scripts/release-app.sh`). Since ADR 28 there are no release images: the
app builds its Python runtime natively on first run.

### Tests

- `just test` — textpipe, API and web suites (redirected to the server).
- `just contract [url]` — the engine HTTP contract, against any engine.
- `just smoke` — compose up, upload, extract, synthesize, `ffprobe` the
  result, clean up.
- `just e2e` — Playwright against a running stack.
- `just prune` — reclaims orphaned docs, stale audio and old exports;
  dry-run by default.

A green run with a large skip count is not a full run: ffmpeg-dependent
tests skip rather than fail when ffmpeg is missing.
