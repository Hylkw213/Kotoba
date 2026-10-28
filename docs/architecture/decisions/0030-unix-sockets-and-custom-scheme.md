# 30. Unix sockets and a custom scheme: the desktop app listens on no port

Date: 2026-10-28

## Status

Accepted. Builds on ADR 28 (native runtime) and ADR 29 (token and Host
checks); it replaces ADR 29's token injection for the desktop app.

## Context

ADR 29 made the local api safe against other web pages, but both servers
still sat on TCP ports (127.0.0.1:8000 and :8101). Any local process, of
any user on a shared machine, can connect to those, and the protection is
a secret that must be injected into every request. A browser on the same
machine can still probe them. The desktop app has exactly one legitimate
client, its own window, so a port is more surface than it needs.

## Decision

- The api (`uvicorn --uds`) and the engine (`ENGINE_UDS`, honored by
  `engines/common/run.py`) listen on unix sockets, `api.sock` and
  `engine.sock`, in `$XDG_RUNTIME_DIR/kotoba/` (else `run/` next to the data
  dir), a directory created 0700. The kernel then enforces that only this
  user can connect. If the path would pass the 108-byte `sun_path` limit
  the app uses `/tmp/kotoba-<uid>/` (checked to be a real directory owned
  by the user). Stale socket files are removed at start and stop.
- The api reaches the engine with an httpx `AsyncHTTPTransport(uds=...)`
  when `ENGINE_UDS` is set. The URL host is only the `Host` header.
- The window loads `kotoba://app`, a privileged (standard, secure,
  fetch-capable, streaming) scheme the main process serves
  (`apps/desktop/src/scheme.js`): `/api/*` is forwarded over `api.sock`
  with the upstream body streamed both ways (1 GiB uploads, Range for
  audio, endless SSE), and everything else is a file from the web build
  with a path containment check and SPA fallback.
- The proxy adds the bearer token, so the page never holds it, sets
  `Host: kotoba`, and drops `Origin` and `Sec-Fetch-*` (the api sees a
  local caller, not a web page). The Host convention: the guards accept
  extra hostnames from `KOTOBA_ALLOWED_HOSTS` / `ENGINE_ALLOWED_HOSTS`
  (comma separated, no ports); the desktop sets both to `kotoba`, and
  compose sets `ENGINE_ALLOWED_HOSTS=engine-kokoro` (which also fixes the
  engine answering 421 to the api there).
- The app window has its own session (`persist:kotoba-app`) whose
  `onBeforeRequest` cancels everything except `kotoba://app/`, `blob:`,
  `data:` and DevTools, so a compromised or buggy page cannot call out or
  scan the local network. Permission requests are denied.

## What stays TCP

`uv run uvicorn`, `just up`/compose and the contract test use ports as
before, still protected by ADR 29's checks. Nothing in the desktop app does.

## Consequences

- No port conflicts (the "port in use" start error is gone).
- The app origin changes, so localStorage from earlier versions is lost.
- Debugging by hand needs `curl --unix-socket` with `Host: kotoba` and the
  token from the api process's environment (apps/desktop/README.md).
- The host-name guard and token remain as defense in depth.
