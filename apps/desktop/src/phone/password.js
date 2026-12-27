// The password a phone signs in with on an always-on server (issue #166;
// scripts/phone-server.js). The desktop app has none: it pairs by QR code.
//
// Only a salted scrypt hash is kept, in <phoneDir>/password.json (0600). It
// is asked for once per phone, which then gets a secret of its own
// (devices.js), so changing it signs nobody out. No `electron` import.
"use strict";

const crypto = require("node:crypto");
const nodeFs = require("node:fs");
const path = require("node:path");
const { promisify } = require("node:util");

const { ensureDir, writePrivate } = require("./identity");

const scrypt = /** @type {(password: string, salt: Buffer, length: number) => Promise<Buffer>} */ (promisify(crypto.scrypt));

const MIN_LENGTH = 8;
const MAX_LENGTH = 200;
const MAX_FAILURES = 10; // per address, then it waits
const BLOCK_MS = 15 * 60 * 1000;
const MAX_TRACKED_IPS = 1024;
const MAX_CHECKING = 4; // a check takes 16 MB and some 50 ms of CPU

/** @param {{ phoneDir: string, fs?: typeof nodeFs, now?: () => number }} options */
function createPassword({ phoneDir, fs = nodeFs, now = () => Date.now() }) {
  const file = path.join(phoneDir, "password.json");
  const failures = new Map(); // ip -> { count, last }
  let checking = 0;

  function load() {
    try {
      const { salt, hash } = JSON.parse(fs.readFileSync(file, "utf8"));
      return { salt: Buffer.from(salt, "base64"), hash: Buffer.from(hash, "base64") };
    } catch {
      return null;
    }
  }

  async function set(password) {
    if (typeof password !== "string" || password.length < MIN_LENGTH) throw new Error(`the password needs at least ${MIN_LENGTH} characters`);
    if (password.length > MAX_LENGTH) throw new Error(`the password can have at most ${MAX_LENGTH} characters`);
    const salt = crypto.randomBytes(16);
    const hash = await scrypt(password, salt, 32);
    ensureDir(fs, phoneDir);
    writePrivate(fs, file, JSON.stringify({ salt: salt.toString("base64"), hash: hash.toString("base64") }));
    failures.clear();
  }

  // "ok" | "wrong" | "unset" | "blocked" (too many wrong ones from `ip`, or
  // too many checks at once).
  async function check(given, ip) {
    const f = failures.get(ip);
    if (f && now() - f.last >= BLOCK_MS) failures.delete(ip);
    const count = failures.get(ip)?.count ?? 0;
    if (count >= MAX_FAILURES || checking >= MAX_CHECKING) return "blocked";
    const want = load();
    if (!want) return "unset";
    // Counted before the check, so that many at once don't get around it.
    if (!failures.has(ip) && failures.size >= MAX_TRACKED_IPS) failures.delete(failures.keys().next().value);
    failures.set(ip, { count: count + 1, last: now() });
    if (typeof given !== "string" || given.length > MAX_LENGTH) return "wrong";
    checking++;
    try {
      const hash = await scrypt(given, want.salt, 32);
      if (want.hash.length !== hash.length || !crypto.timingSafeEqual(hash, want.hash)) return "wrong";
    } finally {
      checking--;
    }
    failures.delete(ip);
    return "ok";
  }

  return { isSet: () => load() !== null, set, check };
}

module.exports = { createPassword, MIN_LENGTH, MAX_FAILURES, BLOCK_MS };
