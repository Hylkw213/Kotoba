// Pairing without a QR code, for a server that has no screen (issue #166;
// scripts/phone-server.js turns it on, the desktop app never does).
//
// While it is open, a phone on the home network that is looking for a server
// (its pairing screen) is told this one's name and a code to pair with
// (GET /phone/v1/offer), so the user only taps the name. It is open while no
// phone is paired, and for OPEN_MS after a paired phone asked to let another
// one in. So the first phone on the network to ask owns the server: whoever
// sets it up pairs at once, and after that it takes a phone that is in.
//
// The code changes with every phone that pairs, so one offer never lets a
// second phone in. No `electron` import.
"use strict";

const crypto = require("node:crypto");

const OPEN_MS = 5 * 60 * 1000;

/** @param {{ enabled?: boolean, devices: { list(): any[] }, now?: () => number }} options */
function createClaim({ enabled = false, devices, now = () => Date.now() }) {
  let openUntil = 0;
  let code = null;

  const isOpen = () => enabled && (devices.list().length === 0 || now() < openUntil);

  return {
    enabled,
    isOpen,
    // Lets one more phone in. Returns until when (epoch ms).
    open() {
      openUntil = now() + OPEN_MS;
      return openUntil;
    },
    // The code to pair with, or null while closed.
    offer() {
      if (!isOpen()) return null;
      code ??= crypto.randomBytes(32).toString("base64url");
      return code;
    },
    // True (and it is closed again) for the code that was offered.
    attempt(given) {
      if (!isOpen() || !code) return false;
      const a = Buffer.from(String(given ?? ""));
      const b = Buffer.from(code);
      if (a.length !== b.length || !crypto.timingSafeEqual(a, b)) return false;
      code = null;
      openUntil = 0;
      return true;
    },
  };
}

module.exports = { createClaim, OPEN_MS };
