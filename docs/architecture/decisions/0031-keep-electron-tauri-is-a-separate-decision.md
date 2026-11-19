# 31. Keep Electron; a Tauri/Rust shell is a size-and-memory decision, not a dev-ergonomics one

Date: 2026-10-31

## Status

Accepted. Reaffirms ADR 25's "Electron, not Tauri" choice. Records the one
condition under which that choice should be revisited, and what the
revisit would have to include.

## Context

Iterating on the desktop app was slow: the working loop was
`just install-app` (assemble resources, electron-builder, `yay -U`,
relaunch) for every change, in every layer. That prompted the question
whether the shell should be something other than Electron, e.g. a Rust
app that talks to the desktop directly.

Looked at honestly, the two things are unrelated:

- The Electron part of Kotoba is a ~1,600-line process manager: spawn the
  api and the engine, serve the web build over `kotoba://app`, proxy
  `/api/*` to a unix socket (ADR 30). The app itself is the React UI
  (reader, library, player, settings) plus the Python api and the torch
  engine. "A Rust app" means either Tauri (a Rust shell around the same
  web UI) or a native Rust GUI (rewriting the whole UI), and neither
  shortens the edit-test loop; a compiled shell lengthens it.
- The slow loop is a workflow problem. Every layer is hot-reloadable as
  it stands: Vite HMR for the web, `uvicorn --reload` for the api (works
  with `--uds`), a watcher restart for the Electron main process. That is
  fixed by a dev mode (`just dev-app`, see `apps/desktop/README.md`),
  with `install-app` left for testing the *packaged* app.
- ADR 25's reason for Electron still holds: playback is MediaSource +
  WebM/Opus (ADR 9). Tauri on Linux renders in WebKitGTK, where that
  depends on GStreamer plugins the user may not have. Electron ships
  Chromium, so playback is the same on every machine.
- A Rust rewrite of the *api* would not remove the Python runtime either:
  the engine is torch and stays Python, so `uv` building a venv on first
  run (ADR 28) stays with it.

## Decision

- Electron stays the shell. Developer ergonomics are addressed with a
  live dev mode, not a different framework.
- The only reason to revisit this is **app size (~100 MB for Chromium)
  or Electron's memory footprint** becoming a problem for users. Not the
  dev loop, not "Rust would be nicer".
- If that day comes, the honest path is **Tauri plus a GStreamer-free
  playback route**: Kotoba would have to stop depending on
  MediaSource/WebM-Opus in the webview and instead decode to PCM itself
  and play through WebAudio (or an equivalent that the shell controls).
  Swapping the shell without solving playback would reintroduce the
  "works on my machine" GStreamer dependency ADR 25 ruled out.
- That is a separate ADR with its own measurements (actual RSS and
  package size vs. a Tauri prototype on this codebase), not an amendment
  to this one.

## Consequences

- No Rust/Tauri work now. `apps/desktop` keeps its shape; changes there
  are small and rare, which is also why its restart-on-save in dev mode
  is acceptable.
- Anyone proposing Tauri later has a checklist: show the size/memory
  problem, and bring a playback design that does not need WebKitGTK's
  media stack.
