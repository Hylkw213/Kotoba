#!/usr/bin/env bash
# Claude Code PreToolUse hook (wired up in .claude/settings.json): refuse
# Bash commands that would *execute* the project on the laptop -- test
# suites, engine/stack bring-up -- and point at the arch-server path
# instead. The laptop is an editor only (CLAUDE.md "Where things run").
#
# The justfile recipes `test`/`contract`/`e2e` already redirect themselves
# to the server (scripts/on-server.sh), so those pass; this catches what
# bypasses the justfile: bare `pytest`, `vitest`, `npm test`, `docker
# compose up`, `just smoke`/`up`/`dev`, and the scripts behind them.
#
# Protocol: tool input JSON on stdin; exit 2 blocks the call and feeds
# stderr back to Claude as the reason; any other exit lets it through.
# Only Bash tool calls are matched (settings.json matcher), and only on
# the laptop -- on the server itself everything is allowed.
#
# Deliberate local run: prefix the command with `KOTOBA_FORCE_LOCAL=1`
# (the same escape hatch the justfile honours).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# On the server everything runs locally by definition.
if "$REPO_ROOT/scripts/on-server.sh" 2>/dev/null; then
    exit 0
fi

cmd=$(jq -r '.tool_input.command // empty' 2>/dev/null || true)
[ -n "$cmd" ] || exit 0

# Already going to the server, or explicitly forced local.
if grep -Eq 'just remote|scripts/remote\.sh|(^|[[:space:]])ssh[[:space:]]|KOTOBA_FORCE_LOCAL=|just deploy|scripts/deploy\.sh' <<<"$cmd"; then
    exit 0
fi

# A command *position*: start of line, or right after ; && || | ( -- so
# `grep pytest` or `cat scripts/smoke.sh` don't trip it.
at_cmd='(^|;|&&|\|\||\||\()[[:space:]]*'

if grep -Eq "${at_cmd}(uv run[^;&|]*[[:space:]]|python3?[[:space:]]+-m[[:space:]]+|)pytest([[:space:]]|$)" <<<"$cmd" \
|| grep -Eq "${at_cmd}(npx[[:space:]]+)?(vitest|playwright)([[:space:]]|$)" <<<"$cmd" \
|| grep -Eq "${at_cmd}npm[[:space:]]+(run[[:space:]]+)?(test|e2e)([[:space:]:]|$)" <<<"$cmd" \
|| grep -Eq "${at_cmd}(\./)?scripts/(smoke|e2e|contract-test|k8s-smoke)\.sh" <<<"$cmd"; then
    cat >&2 <<MSG
BLOCKED: that runs the tests on the laptop, which is an editor only (no GPU, no ffmpeg, 10+ min suite).
Run them on arch-server instead:  just remote test   (or: just remote contract / just remote e2e;
a single file: just remote-shell, or 'just remote test' after narrowing with pytest -k).
For a deliberate quick local run of one file prefix the command with KOTOBA_FORCE_LOCAL=1.
MSG
    exit 2
fi

if grep -Eq "${at_cmd}just[[:space:]]+(smoke|up|dev|build-base|k8s-up|k8s-smoke)([[:space:]]|$)" <<<"$cmd" \
|| grep -Eq "${at_cmd}(\./)?scripts/up\.sh" <<<"$cmd" \
|| grep -Eq "${at_cmd}docker([[:space:]]+compose|-compose)[[:space:]]+(-f[[:space:]]+[^[:space:]]+[[:space:]]+)*(up|build|run|start)([[:space:]]|$)" <<<"$cmd"; then
    cat >&2 <<MSG
BLOCKED: that brings up engines/the stack on the laptop, which is an editor only (no GPU).
The stack runs on arch-server: 'just deploy' pushes committed main and runs 'just up' there;
'just remote-shell' for the dev checkout. Prefix with KOTOBA_FORCE_LOCAL=1 to override on purpose.
MSG
    exit 2
fi

exit 0
