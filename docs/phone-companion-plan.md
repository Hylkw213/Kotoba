# Phone companion app — plan

An Android companion app ("Kotoba" on the phone) that pairs with the desktop
app once via a QR code and afterwards reconnects on its own, over the local
Wi-Fi, to:

- send PDFs/EPUBs from the phone into the library (Android share sheet, or a
  file picker) — imported exactly like a normal upload (`POST /api/docs`);
- browse the library (title, cover, status), start an m4b/mp3 export of a
  book, and download finished exports;
- play downloaded audiobooks: chapters, ±30 s, speed, resume, lock-screen /
  Bluetooth controls, sleep timer, and position sync back to the desktop.

Decisions (from the 2026-11-12 grilling session):

| Topic | Decision |
|---|---|
| Stack | Flutter (`apps/mobile/`), Android only for now, minSdk 29 |
| Distribution | Sideloaded APK (`flutter build apk`), no store |
| Pairing | Once, by QR; afterwards automatic reconnect. Desktop lists paired phones, revocable |
| Listener lifetime | Only while the desktop's **Phone panel** is open (opening it starts the listener, closing stops it) |
| Transport | HTTPS with a persistent self-signed desktop cert, pinned by SHA-256 fingerprint carried in the QR |
| Port | Random free port in **47800–47899** each time the panel opens; one-time `sudo ufw allow 47800:47899/tcp` (+ `5353/udp` for mDNS) — the panel shows the command |
| Reconnect | Phone sweeps remembered hosts × the 100-port range (pinned TLS + auth = the right endpoint); mDNS `_kotoba._tcp` fallback when the desktop's IP changed |
| Where the listener lives | Electron main process (desktop app + `just dev-app` only). The api stays unix-socket-only (ADR 30 holds); the listener proxies an allowlist of `/api/*` routes over the api socket, like `src/scheme.js` |
| Inbound files | Same as a normal upload; no auto-synthesis |

New ADR: `docs/architecture/decisions/0032-phone-companion-lan-listener.md`.

## v2 transport: the desktop dials out (2026-11-12, supersedes the listener)

Testing on the real laptop showed ufw drops every inbound connection, and the
user rejected both a manual `ufw allow` and any permanently open port range.
Goal: transfers as seamless as LocalSend, **zero inbound ports on the
laptop**, same app features, same one-time QR pairing.

Measured: phone → laptop (any port) is dropped by ufw; laptop → phone works
(ufw allows outgoing + established). So **TCP direction flips; HTTP and TLS
roles stay**:

- The **phone** listens on TCP **47800** (fallback 47801–47803 if busy) on
  all IPv4 interfaces, only while the app is in the foreground or a
  transfer runs (foreground service). Nothing else.
- The **desktop** (Electron main process, whenever Kotoba runs and at least
  one phone is paired, or a pairing is in progress) **connects out** to the
  phone. On that TCP socket the desktop is the **TLS server** (same
  persistent self-signed cert, `new tls.TLSSocket(sock, {isServer: true,
  ...})`) and the **HTTP server** (the existing request handler, fed the
  socket with `httpServer.emit("connection", tlsSocket)`). The phone is the
  TLS client (pins `fp`, rejects anything else and closes) and the HTTP
  client. So auth, the allowlist proxy, pairing endpoint, timeouts and the
  whole `/api/*` surface are unchanged; there is no `listen()` anywhere on
  the desktop.
- **Connection pool.** The desktop keeps 2 idle sockets open to each
  connected phone (max 8 total per phone); when a socket gets a request it
  dials a replacement. The phone's `HttpClient.connectionFactory` hands
  each new HTTP connection an idle pooled socket (waits up to 10 s for one),
  using an `http://kotoba-desktop/` base URL because the socket is already
  TLS (the phone never dials). Dead/idle sockets are dropped and redialed.
- **Finding the phone.** Per paired device the desktop remembers the last
  IP:port it reached (recorded from the socket's remote address after an
  authenticated request) **and the network it was on** (`known_nets` in
  devices.json: the /24-or-narrower interface network, e.g. `192.168.1.0/24`,
  newest last, at most 8; devices from before this get the /24 of `last_ip`).
  Every dial hands the desktop's long-lived cert to whoever answers, so the
  desktop only dials networks it has a reason to (no cross-network tracking on
  cafe/hotel Wi-Fi): the 3 s loop dials `last_ip:port` only while that ip is
  inside a local interface network the laptop is on right now; a subnet sweep
  (≤ /24 per interface, ports 47800–3, ≤ 64 concurrent connects, 400 ms
  timeout) covers **every** private subnet only while pairing is active (on
  pairing, then every 2 s), and otherwise (app start, network change, at most
  every 2 min while a paired phone is unreachable) only the subnets in the
  union of the paired phones' `known_nets` that the laptop is on, none = no
  sweep. Dev extra hosts (`KOTOBA_PHONE_EXTRA_HOSTS`) are always swept. A
  sweep candidate is the phone only if the TLS handshake completes (the phone
  only finishes it for our pinned cert) and its first request authenticates.
  New identities use the certificate subject `CN=Kotoba` (no desktop id);
  existing ones are never regenerated (that would un-pair every phone).
- **Abuse limits.** Phone side (`reverse_pool.dart`): handshake limits are per
  remote IP (4 pending, 8 stuck per ip) with large global caps (64 / 256); an
  ip that completed a pinned handshake is trusted and exempt from the global
  caps, so one LAN host flooding silent connections cannot block the real
  desktop. After each handshake the phone also checks that the peer
  certificate's SHA-256 equals the pin (`onBadCertificate` alone is called per
  chain error, so a forged chain `[attacker leaf, real desktop cert]` could
  make it see the pinned cert first). Desktop side (`server.js`/`pairing.js`):
  `/pair` has a token bucket per remote ip (10/s) and failures are counted per
  ip: 20 failures = 429 for that ip for the rest of the code's life; the code
  stays valid for everyone else (256-bit, so guessing is hopeless; there is
  no global failure kill-switch).
- **Pairing.** QR v2: `kotoba-pair:?v=2&id=<desktop_id>&name=<desktop_name>&fp=<fp>&code=<code>`
  (no hosts/port). After scanning, the phone listens and accepts a TLS
  handshake pinned to `fp`; the desktop, in pairing mode, sweeps every 2 s
  until a phone completes the handshake and sends `POST /phone/v1/pair` with
  the code. Codes and expiry unchanged; the rate limit and failure counting are per remote ip (see Abuse limits).
- **Desktop → phone push (LocalSend-style "Send to phone").** New
  listener-owned endpoints (auth required):
  `GET /phone/v1/inbox?wait=25` → long-poll, 200 `{"items":[{"id","export_id","doc_id","title","format","size_bytes","queued_at","chapters"?}]}`
  (returns immediately if non-empty, else after ≤ 25 s with `[]`);
  `POST /phone/v1/inbox/ack {"ids":[...]}` → 204. Items are queued per
  device by the bridge `sendToPhone(deviceId, exportId)` (persisted in
  `<userData>/phone/inbox.json`, survive restarts). The phone, while
  connected, keeps one long-poll running and auto-downloads items with a
  notification ("<title> received from <desktop>"), then acks.
- **Async exports (phone starts, desktop watches).** When a paired phone's
  `POST /api/docs/{id}/exports` through the proxy gets a 2xx with a `job_id`
  (the one small JSON body is tee'd; everything else still streams), the
  desktop remembers `{deviceId, jobId, docId}` in
  `<userData>/phone/watched-exports.json` (0600; reloaded on start) and, while
  anything is watched, polls `GET /api/jobs/{id}` every 10 s. `done` ->
  `sendToPhone(deviceId, jobId)` (inbox, so the phone gets it even if it was
  closed meanwhile; the inbox dedupes); `failed`/`cancelled` -> dropped.
  Both emit `export-finished {deviceId, jobId, status}`. Revoking a device
  drops its watches. `GET /phone/v1/exports/running` (auth, read-only) ->
  `{"exports":[{"job_id","doc_id","title","format","status","progress",
  "stage","message","chapters"?}]}` for that device's still-watched jobs (latest values
  the desktop saw; `progress` as the api reports it; `title`/`format`/`stage`
  may be null until the first poll), so the phone can show everything it
  started even after losing local state.
- **Only some chapters (#104).** The phone sends `chapter_ids` with the export
  request. A desktop up to 0.2.0 ignores them and would make the whole book, so
  the phone only offers it to a desktop that tells its version (`app_version`
  in `hello`). `chapters` ("Chapters 3-4") in the two lists above is only there
  for such a file; the phone marks it and never takes it for the whole book.
- **Every export reaches the phone (discovery).** Exports are no longer
  limited to ones the phone started. While the phone service runs, each
  10 s tick first asks the api `GET /api/exports?status=pending,running`
  (new; `job_id, doc_id, title, format, status, progress, message,
  progress_snapshot`; not in the phone ALLOWLIST) and watches every job it
  has not seen for every paired device -- web-UI exports and ones resumed
  after an api restart (same job id) included. Only jobs active when first
  seen are picked up, so already-finished exports never flood the phone;
  ones that finish later go to every paired device's inbox as above, and
  show in each phone's `/phone/v1/exports/running`.
- **Multi-phone delivery.** `POST /api/exports/{id}/delivered` deletes
  the PC copy. The phone proxy therefore
  answers 204 without forwarding until every still-paired device the file
  was queued to has confirmed; with one phone that is its first confirm.
  The record of recipients is in memory only: after a desktop restart (no
  record) the first confirm is forwarded. A phone that never confirms leaves
  the file on the PC (safe failure).
- **Removed:** the inbound listener and its 47800–47899 range, mDNS, the
  `hosts`/`port` QR fields, the phone's port sweep, ufw instructions, the
  panel-open lease. The Phone panel is now only for pairing, status and
  revoking; connections happen whenever Kotoba runs.
- **Bridge changes** (`window.kotobaDesktop.phone`): drop `start/stop`;
  keep `createPairing/cancelPairing/listDevices/revokeDevice/onStatus`; add
  `status()` → `{devices:[{id,name,connected,lastSeenAt,lastIp}], searching: bool}`
  and `sendToPhone(deviceId, exportId)` → `{queued: true}`. Events:
  `connected {deviceId}`, `disconnected {deviceId}`, `paired {device}`,
  `searching {active}`, `inbox {deviceId, pending}`, `error {code,message}`.

Phone UX: banner "Connected to <desktop>" / "Looking for <desktop> — make
sure Kotoba is open on your computer and you're on the same Wi-Fi". Share
sheet → queued → sent as soon as connected (usually within ~3 s of opening
the app).

## The wire contract (desktop listener ⇄ phone)

Everything below is version 1. Both sides must implement it exactly.

### QR payload

A URI, rendered as a QR code by the desktop:

```
kotoba-pair:?v=1&id=<desktop_id>&name=<desktop_name>&hosts=<ip1>,<ip2>&port=<port>&fp=<fingerprint>&code=<pairing_code>
```

- `id`: stable random desktop id (uuid), persisted with the identity.
- `name`: url-encoded human name (`os.hostname()`).
- `hosts`: every RFC 1918 IPv4 address on an up, non-internal interface,
  excluding virtual/VPN interfaces (names matching
  `^(docker|br-|veth|virbr|tun|tap|wg|proton|pvpn|tailscale|zt)`).
- `port`: the port the listener is bound to right now.
- `fp`: lowercase hex SHA-256 of the listener certificate's DER, no colons.
- `code`: one-time pairing code, 32 random bytes base64url. Valid 5 minutes,
  consumed on first successful use. Wrong guesses don't burn it (256-bit
  code); `/phone/v1/pair` is rate limited per remote ip (~10/s, 429 beyond)
  and an ip with 20 failures gets 429 for the rest of the code's life (v2).
  Only exists while the panel is in "pair a new phone" mode.

### TLS

- Desktop identity: one ECDSA P-256 (or RSA 2048 if the library can't do EC)
  self-signed cert, CN `Kotoba <desktop_id>`, 20-year validity, generated on
  first use, stored in `<userData>/phone/identity.json` (mode 0600) together
  with `desktop_id`. Never regenerated unless that file is deleted (that
  un-pairs every phone, by design).
- Phone: trusts **only** a cert whose DER SHA-256 equals the pinned `fp`.
  No system CAs, no hostname check (the cert has no SAN for LAN IPs).

### Auth

- After pairing, every request carries
  `Authorization: Bearer <device_id>.<device_secret>`.
- Desktop stores, per device, `{id, name, secret_sha256, paired_at,
  last_seen_at}` in `<userData>/phone/devices.json` (0600); compares with
  `crypto.timingSafeEqual`. Unknown / revoked → 401.
- Revoking a device also destroys its open sockets.

### Endpoints (all HTTPS, JSON unless noted)

Listener-owned:

- `POST /phone/v1/pair` (no auth) body `{"code": str, "device_name": str}`
  → 200 `{"device_id", "device_secret", "desktop_id", "desktop_name",
  "app_version"}`;
  401 on a bad/expired/used code. The desktop emits a "paired" status event
  so the panel can show "Pixel 8 connected" and leave pairing mode.
- `GET /phone/v1/hello` (auth; `?fresh=1` from a phone that lost the desktop: its older quiet sockets are closed) → 200 `{"desktop_id", "desktop_name",
  "api_version": 1, "app_version": "0.3.0"}`. This is what the reconnect sweep
  probes. Updates `last_seen_at`. `app_version` is Kotoba's own version, for
  the note in the phone's Settings when the two differ; 0.2.0 and older leave
  it out.

Proxied to the api over its unix socket (auth required; the proxy swaps the
device auth for the per-launch api token and `Host: kotoba`, reusing
`scheme.js`'s header filtering). **Allowlist — anything else is 404:**

| Method | Path |
|---|---|
| GET | `/api/health` |
| GET | `/api/docs`, `/api/docs/{id}`, `/api/docs/{id}/cover` |
| POST | `/api/docs` (multipart upload, body streamed; cap 1 GiB) |
| GET | `/api/docs/{id}/exports` |
| POST | `/api/docs/{id}/exports` |
| GET | `/api/jobs/{id}` |
| POST | `/api/exports/{id}/cancel` |
| GET | `/api/exports/{id}/download` (forward `Range`; 206 passthrough) |
| GET | `/api/exports/{id}/timeline` (new, see below) |
| POST | `/api/exports/{id}/delivered` (phone has the file + timeline; desktop may delete its copy, see docs/archive/audio-retention-plan.md) |
| PUT | `/api/docs/{id}/position` |
| GET | `/api/engines` |
| GET | `/api/docs/{id}/chunks`, `/api/docs/{id}/synthesis`, `/api/docs/{id}/audio/durations` (streaming playback) |
| GET | `/api/docs/{id}/text` (book structure: chapters + exact sentence ranges for the read-along view and stream chapters) |
| GET | `/api/docs/{id}/audio/{chunk_id}.opus` / `.webm` / `.json` (`?e&v&s`; streamed, `Range` forwarded) |
| GET | `/api/docs/{id}/images/{name}` (a book's picture, `name` = `[A-Za-z0-9_-]{1,128}.(jpg\|jpeg\|png\|gif\|webp)`; shown inline in the read-along view) |
| POST | `/api/docs/{id}/synthesis/priority` (`{"chunk_ids": [...], "background"?: bool}`; ask the scheduler for these chunks next; `background: true` = the download manager's look-ahead, ignored since ADR 35 removed the GPU mode (before that: ignored in `full`, served after foreground requests in `balanced`); omitted = foreground) |
| POST | `/api/docs/{id}/synthesis/pause` (no body; the phone stopped listening: drops the book's "listening now" mark that `priority` set, so the computer goes back to its queue; #346) |
| POST | `/api/docs/{id}/synthesis/all` (no body; synthesize the whole book in the background: idempotent append to the generation queue, a no-op when everything is ready) |
| GET | `/api/models` (the voice models and their state, for the Prepare sheet; read-only: the phone can't turn a model on or download it) |
| GET | `/api/engines/{id}/voices/{voice}/preview.opus` (a voice's short sample, made on the computer the first time; the phone uses it only for voices without a shipped clip) |
| GET | `/phone/v1/voice-samples/{engine}/{voice}.opus` (not proxied: the desktop serves the voice clip that ships with the app straight from disk, so the Prepare sheet's samples start at once; 404 when there is none) |
| PATCH | `/api/docs/{id}/settings` (the Prepare sheet's voice switch: the desktop forwards only `engine_id` and `voice_id`, anything else in the body is dropped and a body with neither is a 400) |

`{id}` segments must match `^[A-Za-z0-9_-]{1,128}$`. No SSE: the phone polls
`/api/jobs/{id}` (every 2 s) while an export it started is running.

### Streaming playback

The phone can play a book before any export exists by fetching the same
per-chunk audio the desktop web reader plays (`GET .../audio/{chunk}.opus`
with `e`/`v` from the document and `s=1.0`; playback speed is client-side).
Flow: `GET /api/docs/{id}` (engine/voice, position), `GET .../chunks` (ordered
chunks + sentence ids), `GET .../audio/durations?e&v` (known durations, `null`
for chunks not synthesized yet; refreshed periodically). A chunk that is not
ready answers 404 `{"status":"pending"|"synthesizing"}` (410 `failed` is
permanent). The phone keeps the next few chunks prioritized with
`POST .../synthesis/priority`, polls the missing one with backoff and shows
"Waiting for your computer" until it arrives; it never skips text. A
downloaded export always wins over streaming when one exists. Only the routes
in the table above are reachable; pause/resume of synthesis, SSE and audio
deletion stay desktop-only.

### Progressive download ("transfer while it is still busy")

"Download for offline listening" does not start an export. The phone
(`lib/state/download_manager.dart`) calls `POST .../synthesis/all` (and
re-calls it on every reconnect while parts are missing), then pulls every
non-skipped chunk in reading order starting near the listener's position:
`GET .../audio/{chunk}.opus` and `.json` (word timings), polling
`GET .../synthesis` (and `chunks`/`audio/durations`) for newly ready parts. Files go to
`<app>/chunks/<doc>/<chunk>.opus|.json` next to the cached `text.json`; a
manifest (`<doc>/state.json`) survives restarts. In `full` GPU mode the queue's backlog pass
synthesizes the book from the desktop's reading position; in the default
`balanced` mode backlog work is disabled by design, so the phone also keeps
the next 120 unsynthesized parts requested with `synthesis/priority` and
`background: true` (explicit priority is never gated by the GPU mode;
`synthesis/all` brings the engine up). The `background` flag matters in
`full` mode: there the desktop ignores such requests, because otherwise a
downloading book would re-send its next 120 parts as they finish and the
priority pass would never drain, starving the rest of the queue (a book is
already queued by `synthesis/all`). In `balanced` they are served after every
foreground request (a listener's seeks, the streaming player). Older
desktops ignore the field and treat it as foreground. (Since ADR 35 there
is no GPU mode: the queue always drains, and `background` requests are
always ignored.) Playback uses the streaming backend with a
local-first `ChunkSource`: saved chunks are read from disk, others stream
when connected; offline it pauses at the first missing chunk.

Retention: audio stays on the computer until the user deletes it there; if
that happened before the phone fetched it, the phone's next
`synthesis/all` + priority requests regenerate it. Nothing is "delivered":
there is no export to delete.

### mDNS (fallback discovery)

While listening, advertise `_kotoba._tcp.local`, instance name
`desktop_name`, the current port, TXT `id=<desktop_id>` and `v=1`. Stop
advertising when the listener stops.

### Phone reconnect algorithm

1. Try the last host:port that worked (`/phone/v1/hello`, 1.5 s timeout).
2. Sweep every remembered host × ports 47800–47899, ≤ 64 concurrent probes,
   1.5 s timeout each; first pinned-cert + 200 hello wins.
3. mDNS lookup `_kotoba._tcp`, match TXT `id`, probe its host:port.
4. Otherwise: "Desktop not reachable — open the Phone panel in Kotoba on
   your computer." Retry on pull-to-refresh / app resume.
On success, persist host:port and add the host to the remembered list.

## New api endpoint: export timeline

`GET /api/exports/{id}/timeline` → 200

```json
{
  "export_id": "...", "doc_id": "...", "duration_ms": 1234567,
  "chapters": [{"title": "Chapter 1", "start_ms": 0, "end_ms": 600000}],
  "segments": [{"chunk_id": "...", "sentence_id": "...", "sentence_ids": ["..."], "start_ms": 0, "end_ms": 4200}]
}
```

Written by the export job as a sidecar (`<export>.timeline.json`) from the
same cumulative timeline it already computes for the m4b chapter atoms
(`services/export.py`, `_build_ffmetadata` / `chapter_bounds`). One segment
per included chunk; `sentence_id` = the chunk's first sentence id (the same
id space `PUT /api/docs/{id}/position` takes); `sentence_ids` = all the
chunk's sentence ids in order (any of them maps to the segment; `sentence_id`
is kept for compatibility). Per-sentence start offsets are not available
cheaply (the chunk sidecar has word timings, not sentence ranges), so the
phone maps any sentence in a chunk to the segment start. 404 for exports made before
this existed (the phone then shows no chapters and doesn't sync position).

The phone uses it for the chapter list (both m4b and mp3) and for position
sync: playback time → segment → `PUT position {position_sentence_id,
position_offset_s: time - segment.start}`. The desktop reads
`position_offset_s` as an offset into the saved sentence's CHUNK (web
`usePositionPersistence`), so pushing the chunk's first sentence id with the
chunk-relative offset lands in the right chunk at the right time and never
on a wrong one; and the reverse to offer "Resume
from where you were on the desktop" when the desktop's `last_active_at` is
newer than the phone's last local position update.

## Desktop ⇄ web bridge (`window.kotobaDesktop.phone`)

Added to `app-preload.js`, handled in `main.js` via `src/phone/*`:

- `start()` → `{port, hosts, fingerprint, desktopName}` (idempotent)
- `stop()`
- `createPairing()` → `{uri, qrDataUrl, expiresAt}` (QR PNG rendered in main
  with the `qrcode` npm package)
- `cancelPairing()`
- `listDevices()` → `[{id, name, pairedAt, lastSeenAt, connected}]`;
  `pairedAt`/`lastSeenAt` are epoch milliseconds (`lastSeenAt` may be `null`);
  devices.json keeps ISO strings on disk, converted at the bridge
- `revokeDevice(id)` → `Promise<boolean>` (true if a device was removed)
- `onStatus(cb)` → unsubscribe fn; events
  `{type: "listening"|"stopped"|"paired"|"seen"|"error", ...}`
  (`error` with `code: "port_range_exhausted"` etc.). Payloads:
  `listening` `{port, hosts, fingerprint, desktopName}`; `paired` `{device}`
  (same shape as a `listDevices()` entry); `seen` `{deviceId}`; `error`
  `{code, message}`

The web app shows a **Phone** entry only when `window.kotobaDesktop?.phone`
exists. Opening it calls `start()`, closing calls `stop()`. The panel shows:
paired phones (last seen, revoke), "Pair a new phone" → QR + countdown, the
listening address, and a collapsible "Phone can't connect?" hint with
`sudo ufw allow 47800:47899/tcp` and `sudo ufw allow 5353/udp`.

## Work packages

| # | Scope (owned files) | Depends on |
|---|---|---|
| A | Desktop listener: `apps/desktop/src/phone/**`, `apps/desktop/test/phone*.test.js`, edits to `main.js`, `app-preload.js`, `package.json`, `apps/desktop/README.md`, the ADR; a standalone dev runner `apps/desktop/scripts/phone-dev-server.js` | contract above |
| B | Export timeline: `apps/api/app/services/export.py`, `apps/api/app/routers/exports.py`, `apps/api/tests/test_export*.py` | — |
| C | Web Phone panel: new `apps/web/src/components/PhonePanel*.tsx`, small edits to `lib/desktop.ts` and the sidebar entry point | bridge API above |
| D1 | Flutter app core: `apps/mobile/**` — scaffold, pinned client, pairing scanner, reconnect, library/exports/jobs, downloads, share-sheet upload | contract above |
| D2 | Flutter player: `apps/mobile/lib/player/**` + wiring — audio_service/just_audio, chapters, sleep timer, position sync | D1 |
| R | Read-only review of the whole change + an end-to-end check: real api on a unix socket + `phone-dev-server.js` + the Dart protocol client | all |

Build hygiene (user rule: nothing outside `~/aldea`): every Flutter/Gradle
command runs with `PUB_CACHE=~/aldea/.scratch/pub-cache` and
`GRADLE_USER_HOME=~/aldea/.scratch/gradle`; the justfile recipes
(`just mobile-test`, `just mobile-apk`) set them.
