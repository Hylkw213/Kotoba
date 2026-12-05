# 32. Phone companion: the desktop dials out, it never listens

Date: 2026-11-12

## Status

Accepted (revised 2026-11-12). The first version of this ADR opened an opt-in
LAN listener in the main process; this revision replaces it. ADR 30 ("the
desktop app listens on no port") holds without exception. The wire contract
and the transport spec are in `docs/phone-companion-plan.md` ("v2 transport:
the desktop dials out").

## Context

An Android companion app should send PDFs/EPUBs to the library, start and
download exports, play them, and receive "send to phone" pushes. The phone has
to reach the desktop over the local Wi-Fi.

ADR 30 made the api a unix socket on purpose: a TCP port is reachable by every
device on the network, and the api (upload, export, settings, library folder)
was never meant to face one. The first design of this ADR added one narrow
exception, a listener on a random port in 47800-47899 while the Phone panel
was open. Testing it on the real laptop showed that **ufw drops every inbound
connection** to it (measured: phone to laptop on any port is dropped; laptop to
phone works, because ufw allows outgoing and established traffic). The user
rejected both a manual `sudo ufw allow ...` and any permanently open port
range: the requirement is **no open ports on the laptop**, with transfers as
seamless as LocalSend.

## Decision

TCP direction flips; the HTTP and TLS roles stay as they were.

- **The phone listens, the desktop connects.** The phone listens on TCP 47800
  (47801-47803 if busy) on its IPv4 interfaces, only while its app is in the
  foreground or a transfer runs. The desktop (Electron main process,
  `apps/desktop/src/phone/`) connects out to it with `net.connect`. On that
  socket the desktop is the **TLS server** (`new tls.TLSSocket(sock,
  {isServer: true, ...})` with the persistent self-signed cert) and the **HTTP
  server**: an `http.Server` that never calls `listen()` and is fed secured
  sockets with `emit("connection", socket)`. The phone is the TLS client (it
  pins the cert's SHA-256, carried in the QR) and the HTTP client. Auth, the
  pairing endpoint, the `/api/*` allowlist proxy, timeouts and revocation are
  unchanged.
- **Connection pool.** For each connected phone the desktop keeps 2 idle
  secured sockets (at most 8 in all); when a socket receives its first request
  a replacement is dialed, and dead sockets are dropped. The phone's
  `HttpClient` takes an idle pooled socket per new HTTP connection.
- **Finding the phone.** Per paired device the desktop remembers the last
  ip:port it reached (`devices.json`, set after an authenticated request on a
  dialed socket) and retries it every 3 s while not connected. A subnet sweep
  (every host of each private IPv4 interface subnet, /24 at most, ports
  47800-47803, at most 64 connects in flight, 400 ms connect timeout) runs on
  app start, on pairing (every 2 s while pairing), on network change
  (interfaces polled every 10 s) and at most every 2 minutes while a paired
  phone is unreachable. A swept socket counts as the phone only if the TLS
  handshake completes (the phone only finishes it for our pinned cert) and its
  first request authenticates or pairs; otherwise it is closed and not retried
  until the next sweep. mDNS is gone, with the `bonjour-service` dependency.
- **Lifetime.** The service runs for the app's lifetime once the api is up
  (started by `main.js`), not only while the Phone panel is open. The panel is
  for pairing, status and revoking. Quitting closes every dialed socket and
  timer.
- **Pairing** by QR, as before but v2: `kotoba-pair:?v=2&id=&name=&fp=&code=`
  (no hosts or port). The one-time code is valid 5 minutes, consumed on use,
  dead after 1000 failed attempts, and `/phone/v1/pair` is rate limited. Pairing
  mints a device id and secret; only the secret's SHA-256 is stored, compared
  in constant time. Revoking a device destroys its sockets, clears its inbox
  and stops dialing it.
- **Send to phone.** `GET /phone/v1/inbox?wait=25` (long poll) and
  `POST /phone/v1/inbox/ack` serve a per-device queue persisted in
  `<userData>/phone/inbox.json` (0600); the bridge's `sendToPhone(deviceId,
  exportId)` validates the export through the api socket and queues it.
- **Not the api.** The api stays unix-socket-only. The request handler proxies
  an exact allowlist of `/api/*` routes over `api.sock` with the per-launch
  token and `Host: kotoba`, reusing `src/scheme.js`'s header filtering.
  Deletion, folder scanning and everything else are 404. Two later
  additions are narrow: SSE only for the phone's own remote-control stream,
  and `/api/settings` only for the four player settings the phone syncs
  (`auto_rewind`, `skip_back_s`, `skip_forward_s`, `start_at_body`), which
  the proxy filters in both directions, so a phone can't read or change the
  library folder or any other setting (fixed 2026-12-05). Id
  path segments are validated; uploads are capped at 1 GiB; bodies stream.
- Dependencies: `selfsigned` (cert), `qrcode` (QR PNG).

## Consequences

- The laptop opens no port at all, so no firewall rule is needed and ufw can
  stay as strict as it is. Anything that could talk to the desktop must be a
  host the desktop chose to dial, and it still has to present the right
  handshake behaviour (pin) and then a device secret.
- Discovery costs outbound connection attempts: a sweep touches up to ~1000
  addresses per /24 and subnet (4 ports each), bounded to 64 in flight, and
  only while a phone is paired or pairing is on.
- The phone's own listener is reachable by LAN peers, but it only completes a
  TLS handshake with the desktop's pinned certificate, and serves nothing
  without the desktop's requests being authenticated by the phone side.
- The identity is permanent: deleting `phone/identity.json` un-pairs every
  phone.
- The renderer's session is unchanged (ADR 30's rule still holds); only the
  main process dials out.
- `scripts/phone-dev-server.js` runs the same dialing service under plain node
  for end-to-end tests with the phone app.
