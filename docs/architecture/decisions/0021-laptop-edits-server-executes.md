# 21. The laptop edits, the server executes — enforced, not advised

Date: 2026-09-21

## Status

Accepted. **Superseded 2026-09-29** for the "executes" half: Kotoba itself
runs entirely on one machine now, via the Electron desktop app (ADR 25) or
`just up` — there is no longer a production instance on `arch-server` to
deploy to. `arch-server` remains optional infrastructure for the two
things a laptop genuinely can't do: a full test run (`just remote
<recipe>`, since the laptop has no GPU) and building release images/packages.
The mechanism below (the redirect + `PreToolUse` hook) is otherwise
unchanged.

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
