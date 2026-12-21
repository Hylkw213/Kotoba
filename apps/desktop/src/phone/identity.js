// The desktop's persistent TLS identity for the phone companion: a
// self-signed ECDSA P-256 cert plus a stable desktop id, kept in
// <phoneDir>/identity.json (0600, dir 0700). Phones pin the cert's SHA-256
// fingerprint, so it's never regenerated unless that file is deleted (which
// un-pairs every phone, by design). No `electron` import.
"use strict";

const crypto = require("node:crypto");
const nodeFs = require("node:fs");
const path = require("node:path");

const FILE = "identity.json";
const VALID_YEARS = 20;

// Lowercase hex SHA-256 of the certificate's DER encoding, no colons.
function fingerprintOf(certPem) {
  return crypto.createHash("sha256").update(new crypto.X509Certificate(certPem).raw).digest("hex");
}

// The subject is just "Kotoba": the cert is shown to anyone we dial, so it
// carries no desktop id (older identities keep their "Kotoba <id>" CN; they
// are never regenerated, that would un-pair every phone).
async function generateCert() {
  // Loaded lazily so tests that inject `generate` don't pay for it.
  const selfsigned = require("selfsigned");
  const notBeforeDate = new Date();
  const notAfterDate = new Date(notBeforeDate);
  notAfterDate.setFullYear(notAfterDate.getFullYear() + VALID_YEARS);
  const pems = await selfsigned.generate([{ name: "commonName", value: "Kotoba" }], {
    keyType: "ec",
    curve: "P-256",
    algorithm: "sha256",
    notBeforeDate,
    notAfterDate,
  });
  return { cert: pems.cert, key: pems.private };
}

// Writes `data` to `file` with mode 0600 (written to a temp file first so a
// crash never leaves half a JSON document behind).
function writePrivate(fs, file, data) {
  const tmp = `${file}.tmp`;
  fs.writeFileSync(tmp, data, { mode: 0o600 });
  fs.chmodSync(tmp, 0o600);
  fs.renameSync(tmp, file);
}

function ensureDir(fs, dir) {
  fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
  fs.chmodSync(dir, 0o700);
}

// Resolves { desktopId, cert, key, fingerprint }.
/** @param {{ phoneDir: string, fs?: typeof nodeFs, generate?: (desktopId: string) => Promise<{ cert: string, key: string }>, randomUUID?: () => string }} options */
async function loadOrCreate({ phoneDir, fs = nodeFs, generate = generateCert, randomUUID = crypto.randomUUID }) {
  const file = path.join(phoneDir, FILE);
  try {
    const stored = JSON.parse(fs.readFileSync(file, "utf8"));
    if (stored.desktop_id && stored.cert && stored.key) {
      return { desktopId: stored.desktop_id, cert: stored.cert, key: stored.key, fingerprint: fingerprintOf(stored.cert) };
    }
  } catch {
    // missing or unreadable: make a new identity
  }
  ensureDir(fs, phoneDir);
  const desktopId = randomUUID();
  const { cert, key } = await generate(desktopId);
  const fingerprint = fingerprintOf(cert);
  writePrivate(fs, file, JSON.stringify({ desktop_id: desktopId, cert, key, fingerprint }, null, 2));
  return { desktopId, cert, key, fingerprint };
}

module.exports = { loadOrCreate, fingerprintOf, ensureDir, writePrivate };
