# Kotoba Connect: one listening session across desktop and phone

Spotify-Connect-style playback between the desktop app and the paired phone
companion. Either device can see what the other is playing, control it
(play/pause, skip, chapter, seek, speed, stop), and move playback to itself or
to the other device at the same spot. At most one device plays at a time.

Builds on the "now playing" report already in place
(`PUT /api/phone/now-playing`, SSE `now_playing`, `NowPlayingBar`). The phone
never accepts connections from the desktop, so every desktop->phone message
travels over a long-lived stream the **phone** opens through the existing
reverse connection (ADR 32): the desktop dials the phone, the phone makes
HTTP requests over that socket, the desktop main process proxies an allowlist
of `/api/*` routes to the api (`apps/desktop/src/phone/server.js`).

## Shared shapes

**PlaybackState** (what a device reports about itself):

```json
{"doc_id": "doc-...", "export_id": "exp-..." | null, "title": "...",
 "chapter_title": "..." | null, "playing": true, "position_ms": 81446,
 "duration_ms": 19771208 | null, "speed": 1.0,
 "sentence_id": "b39:s0" | null, "offset_s": 3.2 | null,
 "device_name": "..." | null}
```

`sentence_id` + `offset_s` mean exactly what `PUT /api/docs/{id}/position`'s
`position_sentence_id` + `position_offset_s` mean (offset into that
sentence's chunk), so the receiving device can start at the same spot.
`doc_id: null` = nothing loaded. The api adds `updated_at` (server ISO time).
A playing state not refreshed for 60 s is stale (GET returns null); senders
heartbeat every 10 s while playing and send once on every change.

**Command** (sent to a device, executed by its player):

```json
{"id": "<api-assigned>", "action": "play" | "pause" | "toggle" | "seek" |
 "skip" | "chapter" | "speed" | "stop" | "open",
 "position_ms": int,          // seek: absolute
 "delta_ms": int,             // skip: relative, e.g. -15000 / +30000
 "delta": -1 | 1,             // chapter: previous / next
 "speed": float,              // speed
 "doc_id": str, "sentence_id": str|null, "offset_s": float|null,
 "autoplay": bool}            // open: load that book at that spot (and play)
```

`stop` = pause and unload the player (it disappears from the other side).
`open` is how a transfer starts the book on the target device.

## API (apps/api, `app/routers/phone.py` + a new `app/routers/connect.py` if cleaner)

| Method | Path | Who calls | What |
|---|---|---|---|
| PUT/GET/DELETE | `/api/phone/now-playing` | phone / web | exists; add optional `offset_s`, `device_name` (body) |
| PUT/GET/DELETE | `/api/desktop/now-playing` | web player / phone | the desktop's own PlaybackState; SSE `desktop_now_playing` on the global topic |
| POST | `/api/phone/command` | web | queue a Command for the phone -> 202 `{"id"}`; **409** `{"detail":"phone_not_connected"}` when no phone has the remote stream open |
| POST | `/api/desktop/command` | phone | Command for the desktop web player -> published as SSE `desktop_command` on the global topic; 202 `{"id"}` |
| GET | `/api/phone/remote` | phone | **SSE**, long-lived. On connect: `desktop_now_playing` snapshot. Then `command` (Command) and `desktop_now_playing` (state or null) events, plus a `: ping` comment every 15 s (must be shorter than the desktop proxy's stream idle timeout). Also `bookmarks.changed`, `doc.position`, `words.changed` and `reference.changed` (a book's translation: the phone reads it again when `text_changed`). |
| GET | `/api/phone/remote-status` | web | `{"connected": bool, "device_name": str|null}`; changes are also published as SSE `phone_remote` with the same body |

In memory only. One phone. Commands to a phone are delivered live to the
open remote stream(s) only, never queued (a stale "play" after a reconnect
would be wrong). `device_name` for the phone: body value if given, else the
proxy's `X-Kotoba-Device-Name` header.

Built-as details: `/api/desktop/now-playing` PUT/DELETE are called by the web
player directly (not on the phone allowlist; the phone only GETs it, plus
receives it over the remote stream). Commands are validated (422 on unknown
`action`, `delta` not +-1); the id is a uuid hex. `phone_remote` is published
on every remote-stream open/close; `device_name` is null while disconnected.
The remote stream's keepalive is a `: ping` comment (the global stream uses
`: keepalive`).

Desktop proxy allowlist additions (`server.js`): `GET /api/phone/remote`
(streaming response, no buffering, idle timeout satisfied by the pings),
`POST /api/desktop/command`, `GET /api/desktop/now-playing`.

## Behaviour rules (both devices)

1. **One player at a time.** When a device starts playing (user action or a
   command) and the *other* device's last state is `playing: true`, it sends
   the other a `pause` command. Devices never pause themselves just because
   they saw the other's state.
2. **Transfer here** ("Play here" / pick this device): send the other device
   `pause`, then load the book locally at the other's
   `sentence_id`/`offset_s` (fallback: `position_ms` when both run the same
   export, else the doc's saved position) and play.
3. **Transfer there** (pick the other device): pause locally, send the other
   `open {doc_id, sentence_id, offset_s, autoplay: true}`; the local player
   stays loaded but paused (so the other device's bar shows the session).
4. **Remote control** of the other device sends commands; the UI updates
   from the state reports that follow, not optimistically (except a local
   interpolating progress bar between reports, as `NowPlayingBar` does).
5. Commands to an unreachable device fail quietly with a short inline
   message ("Phone not connected"), never a modal.

## UI

**Desktop (apps/web)**
- `NowPlayingBar` (phone is active) becomes a full remote: play/pause,
  back 15 s / forward 30 s, previous/next chapter, a seekable progress bar,
  speed menu, **Play here**, and a stop (x) button. Device label as now.
- A **devices button** (Spotify's "Connect to a device" icon) in the desktop
  player bar and in the phone bar: popover listing "This computer" and the
  phone (with connected/offline state), the active one highlighted; picking
  the other one transfers playback there.
- The web player reports its PlaybackState to `/api/desktop/now-playing`
  (book loaded, play/pause/seek/chapter/speed changes + 10 s heartbeat,
  DELETE when the player closes) and executes `desktop_command` events.

**Phone (apps/mobile)**
- Opens `GET /api/phone/remote` whenever connected to the desktop and
  reconnects with backoff; executes `command` events through the player
  controller; keeps the latest `desktop_now_playing`.
- When the desktop has a book loaded and the phone is not playing: a
  "Playing on <desktop>" / "Paused on <desktop>" bar above the bottom nav
  (like Spotify's green bar), with title/chapter/progress, play/pause,
  skip, and tap -> a sheet with the full remote (chapter, seek, speed,
  **Play here**, stop).
- A devices button in the player screen and the mini-player: "This phone"
  / "<desktop name>"; picking the desktop transfers there.
- `open` for a book with a downloaded export plays the download at the
  matching timeline position; otherwise it streams ("Listen now") from that
  sentence.
