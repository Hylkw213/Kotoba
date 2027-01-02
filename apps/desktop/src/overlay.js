// The "screen overlay" hand-off (opt-in, Settings -> Playback ->
// "Show text overlay on screen"): the web app pushes the sentence being read
// through app-preload.js, and this module publishes it as a small JSON file,
// <socket dir>/now-reading.json, which the Omarchy shell plugin
// (integrations/omarchy/kotoba.overlay) watches and draws at the top of the
// screen. The file lives next to the unix sockets ($XDG_RUNTIME_DIR/kotoba/,
// 0700) so no other user can read what you're listening to.
//
// Written IN PLACE (open + truncate + write), deliberately not tmp+rename:
// the plugin's FileView watches the path, and a rename would replace the
// inode it is watching. The reader tolerates the brief empty/partial read
// that implies (it ignores unparseable content).
"use strict";

const path = require("node:path");

const FILE_NAME = "now-reading.json";
const MAX_TEXT = 1000;
const MAX_TITLE = 200;

function clip(v, max) {
  return typeof v === "string" ? v.slice(0, max) : "";
}

// An integer in [lo, hi], else `dflt`.
function int(v, lo, hi, dflt) {
  return Number.isInteger(v) && v >= lo && v <= hi ? v : dflt;
}

// Untrusted renderer input -> a safe state, or null if it isn't a state at all.
function sanitize(raw) {
  if (!raw || typeof raw !== "object") return null;
  const visible = raw.visible === true;
  const text = visible ? clip(raw.text, MAX_TEXT) : "";
  let wordStart = visible ? int(raw.wordStart, 0, text.length, -1) : -1;
  let wordEnd = visible ? int(raw.wordEnd, 0, text.length, -1) : -1;
  if (wordStart < 0 || wordEnd <= wordStart) wordStart = wordEnd = -1;
  return {
    visible,
    text,
    title: visible ? clip(raw.title, MAX_TITLE) : "",
    prev: visible ? clip(raw.prev, MAX_TEXT) : "",
    wordStart,
    wordEnd,
  };
}

// `fs` and `now` are injected so tests need no real files or clock.
function createOverlay({ dir, fs, now = Date.now }) {
  const file = path.join(dir, FILE_NAME);
  const write = (state) => {
    try {
      fs.writeFileSync(file, JSON.stringify({ ...state, updated: now() }), { mode: 0o600 });
    } catch (err) {
      // A display nicety: never worth surfacing.
      console.error("[kotoba] overlay write failed:", err.message);
    }
  };
  let stopped = false;
  return {
    file,
    // Returns true if something was written.
    set(raw) {
      const state = sanitize(raw);
      if (!state || stopped) return false;
      write(state);
      return true;
    },
    hide() {
      write({ visible: false, text: "", title: "", prev: "", wordStart: -1, wordEnd: -1 });
    },
    // Kotoba quits: hidden for good, as the page reads on until the processes
    // have stopped.
    stop() {
      stopped = true;
      this.hide();
    },
  };
}

module.exports = { createOverlay, sanitize, FILE_NAME, MAX_TEXT, MAX_TITLE };
