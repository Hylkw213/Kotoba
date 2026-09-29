# 21. The laptop edits, the server executes — enforced, not advised

Date: 2026-09-21

## Status

Superseded (2026-09-29). With the Electron desktop app (ADR 25) Kotoba
runs entirely on one machine, so the forced redirect
(`scripts/on-server.sh`) and the `PreToolUse` guard hook were removed:
tests run locally, one file or test at a time while iterating. There is
no longer a production instance on `arch-server` either (`just deploy`
and friends are gone); `just remote <recipe>` remains as an opt-in way to
run the full suite there, and release images/packages are built there.

## Context

Development happens on a laptop with no GPU, where the API test suite takes
ten minutes or more and anything touching an engine cannot run at all. The
GPU box is a separate machine on the tailnet. "Remember to run the tests on
the server" is not a control.

## Decision

Two checkouts on the server with distinct roles: `~/aldea/Kotoba-dev`,
which `just remote <recipe>` mirrors the *working tree* into (uncommitted
edits included) and runs recipes in, and `~/aldea/Kotoba`, the production
instance updated only from committed `main` via `just deploy`. The split is
enforced: `just test`/`contract`/`e2e` redirect themselves to the server
when the hostname is wrong, and a `PreToolUse` hook blocks bare `pytest`,
`vitest`, `npm test` and `docker compose up` on the laptop.
`KOTOBA_FORCE_LOCAL=1` is the single sanctioned escape hatch.

## Consequences

- The fast, wrong habit is unavailable rather than discouraged.
- Development and production cannot collide on ports or data, because they
  are different checkouts.
- A green run with a large skip count is not a full run — ffmpeg-dependent
  tests skip rather than fail when ffmpeg is missing, so the server needs
  ffmpeg, node/npm and rsync installed for a run to mean anything.
- The server suspends rather than powers off (a real power-off sometimes
  failed to come back over Wake-on-LAN), so both recipes may need to wake
  it first.

## Source

`scripts/on-server.sh`, `scripts/remote.sh`, `.claude/settings.json`,
`CLAUDE.md` (`scripts/deploy.sh`, referenced when this was written, was
removed 2026-09-29 along with the production instance it deployed to)
