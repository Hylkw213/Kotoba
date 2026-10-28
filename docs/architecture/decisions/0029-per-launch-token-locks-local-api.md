# 29. Per-launch token locks the local API to the desktop app

Date: 2026-10-28

## Status

Accepted.

## Context

The api (127.0.0.1:8000) and the Kokoro engine (127.0.0.1:8101) had no
auth and no Host/Origin checks. Binding to loopback keeps other machines
out, but not other web pages in the user's own browser:

- CSRF: any page can `fetch("http://127.0.0.1:8000/api/...", {method:
  "POST"})` (a no-cors or form POST needs no preflight), deleting
  documents, changing settings, or starting work.
- DNS rebinding: a page on `evil.example` whose DNS flips to 127.0.0.1 is
  then same-origin with the api and can read everything back.

## Decision

- Both servers run a pure-ASGI middleware (not `BaseHTTPMiddleware`, which
  can interfere with SSE streaming) (`apps/api/app/security.py`,
  `engines/common/security.py`, kept identical in logic). In order:
  1. `Host` must be `127.0.0.1` or `localhost`, any port, else 421. This
     alone defeats rebinding, since the attacker's page sends its own
     hostname.
  2. A present `Origin` must be `http://127.0.0.1|localhost:<Host's port>`,
     and `Sec-Fetch-Site: cross-site` is refused, else 403 (CSRF).
  3. If a token is configured, every `/api/*` request except
     `/api/health` (engine: every path except `/health`) needs
     `Authorization: Bearer <token>`, compared in constant time, else 401.
- The Electron main process makes a fresh 32-byte token per launch, gives
  it to the api (`KOTOBA_API_TOKEN`) and both processes (`ENGINE_TOKEN`),
  and adds the header to all requests to the app origin with
  `webRequest.onBeforeSendHeaders`. That covers fetch, EventSource and
  media elements, which can't set headers themselves. The api sends the
  engine token on every engine request.
- Dev mode: with the token variables unset (plain `uv run`, tests) only
  rules 1 and 2 apply and the api logs a warning. `npm start` still gets a
  token, since it uses the same launch path.
- Smaller fixes made together: upload magic-byte sniffing (415) and a
  configurable size cap (`KOTOBA_MAX_UPLOAD_BYTES`), validation of the
  audio `e`/`v` params that become path segments, a path containment check
  in the SPA fallback, http(s)-only `shell.openExternal`, and a pinned HF
  revision for Kokoro voice packs.

## Consequences

- A browser tab pointed at `http://127.0.0.1:8000` during a desktop session
  now gets 401 for API calls. That is intended; use the app window.
- Anything reaching the servers under another hostname (compose service
  names, a LAN address) gets 421. The retired compose setup would need an
  allow-list added.
- The token is visible to local processes of the same user (environment,
  `/proc`). This protects against the browser and the network, not against
  other software running as the user.
- kokoro's own model and config downloads still follow the HF `main`
  branch; the library has no revision parameter.
