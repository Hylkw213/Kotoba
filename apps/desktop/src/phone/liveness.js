// Is a connected phone still there? (#257)
//
// TCP keepalive notices a vanished phone only on an idle socket: it never
// probes one with unacknowledged data. The phone's remote stream (SSE,
// GET /api/phone/remote) gets ": ping" every 15 s, so after the phone's
// Wi-Fi went off that socket kept retransmitting until the kernel gave up
// (tcp_retries2, about 15 minutes), and the phone stayed "connected" all
// that time. The pings also kept server.js's idle timeout from firing.
//
// So the dialer asks this module, every `checkMs`, whether each connected
// phone has shown a sign of life in the last `silentMs`:
//   - bytes RECEIVED from it on any of its sockets (`raw.bytesRead`). An
//     open phone always sends: a hello every 5 s in the foreground, and the
//     inbox long-poll (`?wait=25`) at least every ~25 s while connected.
//   - or data it ACKNOWLEDGED: a socket whose writes were backed up at the
//     previous check (queued in libuv or in the TLS socket: the kernel's
//     send buffer was full) and since then the kernel took more of them.
//     A full send buffer only takes more when the peer acknowledges, so a
//     download the phone is receiving keeps it alive even when the phone
//     sends nothing else for minutes (its inbox loop waits for the
//     download). A ping trickle to a vanished phone never backs up, so it
//     never counts.
// Sockets are only read (counters), never listened to: a "data" listener
// on the raw socket under a TLSSocket would take its data.
// No `electron` import.
"use strict";

// What the kernel has taken of the writes so far: what was written minus
// what libuv still queues. `_handle.writeQueueSize` is internal but has
// been there since Node 0.x; without it this counts every write (then only
// received bytes are trustworthy, see `backlogged`).
function queued(sock) {
  const h = sock && sock._handle;
  return h && typeof h.writeQueueSize === "number" ? h.writeQueueSize : 0;
}

function accepted(raw) {
  return (raw.bytesWritten || 0) - queued(raw);
}

function backlogged(raw, tls) {
  return queued(raw) > 0 || queued(tls) > 0 || (!!tls && (tls.writableLength || 0) > 0);
}

/** @param {{ silentMs: number, now?: () => number }} options */
function createLiveness({ silentMs, now = Date.now }) {
  const lastAlive = new Map(); // deviceId -> ms
  const seen = new WeakMap(); // raw socket -> { read, accepted, backlogged }

  // A request or an authentication from the device: alive now.
  function touch(deviceId) {
    lastAlive.set(deviceId, now());
  }

  // Looks at the device's sockets ([{ raw, tls }]); returns true when one
  // of them showed a sign of life since the previous call.
  function observe(deviceId, sockets) {
    let alive = false;
    for (const { raw, tls } of sockets) {
      if (!raw) continue;
      const cur = { read: raw.bytesRead || 0, accepted: accepted(raw), backlogged: backlogged(raw, tls) };
      const prev = seen.get(raw);
      if (prev && (cur.read > prev.read || (prev.backlogged && cur.accepted > prev.accepted))) alive = true;
      seen.set(raw, cur);
    }
    if (alive) touch(deviceId);
    else if (!lastAlive.has(deviceId)) touch(deviceId); // first look: the clock starts now
    return alive;
  }

  // Nothing from the device for longer than `silentMs`.
  function silent(deviceId) {
    const t = lastAlive.get(deviceId);
    return t !== undefined && now() - t > silentMs;
  }

  // How long ago the device last showed a sign of life.
  function quietMs(deviceId) {
    const t = lastAlive.get(deviceId);
    return t === undefined ? 0 : now() - t;
  }

  function forget(deviceId) {
    lastAlive.delete(deviceId);
  }

  return { touch, observe, silent, quietMs, forget };
}

module.exports = { createLiveness, accepted, backlogged };
