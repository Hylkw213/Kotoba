# Security policy

## Supported versions

Kotoba is pre-1.0. Only the latest release receives security fixes.

## Reporting a vulnerability

Please report vulnerabilities privately through GitHub's private vulnerability
reporting:

<https://github.com/Hylkw213/kotoba/security/advisories/new>

Do not open a public issue or discussion for a suspected vulnerability. Include
the Kotoba version, how you installed it, and steps to reproduce.

Kotoba is maintained by one person, so handling is best-effort: expect an
acknowledgement when I can get to it, a fix in a later release if the report
is valid, and credit in the changelog if you want it.

## Security model

Kotoba is a single-user, fully local app. The design goal is that nothing on
the network, and no web page in your browser, can reach it. The decisions are
recorded in ADRs 29, 30 and 32 under `docs/architecture/decisions/`.

- **No TCP ports in the desktop app.** The api and the Kokoro engine listen on
  unix sockets in `$XDG_RUNTIME_DIR/kotoba/` (`api.sock`, `engine.sock`); the
  directory is created with mode 0700. The window loads a custom `kotoba://app`
  scheme served by the Electron main process, which proxies `/api/*` over the
  socket. The renderer's other network access is blocked (ADR 30).
- **Per-launch bearer token.** The main process generates a fresh random token
  on every launch and gives it to the api and the engine. Every `/api/*`
  request (engine: every path) except the health endpoint must carry it, else
  401 (ADR 29).
- **Host and Origin checks.** Both servers reject any `Host` other than
  `127.0.0.1`/`localhost` (421) and any cross-site `Origin` or
  `Sec-Fetch-Site` (403), which defeats CSRF and DNS rebinding (ADR 29).
- **Phone companion.** The desktop never listens for the phone. The phone
  listens on TCP 47800 (47801-47803 if busy) only while its app is active, and
  the desktop connects out to it. Pairing is a one-time QR code that carries
  the desktop certificate's SHA-256 fingerprint (pinned by the phone) and a
  one-time code valid for 5 minutes. Pairing mints a per-device secret; only
  its hash is stored on the desktop, and a device can be revoked. Over this
  link the desktop serves only an allowlist of `/api/*` routes (ADR 32).

## Scope

In scope:

- The desktop app, api, engine, and phone companion as shipped in a release.
- Bypassing the token, Host or Origin checks, escaping the unix-socket
  boundary, or opening a network listener on the desktop.
- Weaknesses in QR pairing, certificate pinning, or the phone allowlist.
- Malicious PDF/EPUB input leading to code execution or file access outside the
  library.

Out of scope:

- The Docker compose dev stack (`just up`, `just dev`). It binds `127.0.0.1`
  and runs without a token unless `KOTOBA_API_TOKEN`/`ENGINE_TOKEN` are set;
  only the Host/Origin checks apply, and the api logs a dev-mode warning. This
  is a documented developer mode, not a supported deployment. Do not expose it
  to a network.
- Attacks that need local code execution as your user, or physical access.
- Vulnerabilities in third-party dependencies with no demonstrated impact on
  Kotoba (report those upstream).
