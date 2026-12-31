// Why setting up the Python runtime failed, in words a person can act on
// (#253). A network cut and a full disk used to give the same "Setup
// couldn't finish ... Retry continues", with the cause only at the end of
// uv's output, under a long list of "Downloading ..." lines; and Retry can't
// help with a full disk.
//
// classifySetupError(err) sorts a failure from runtime.js's install() by
// its error code (Node's fetch and fs: ENOTFOUND, ENOSPC, ...) and the text
// of uv's output (Rust's "(os error N)", uv's own messages):
//   no_space    the check before setup found too little free space
//   disk_full   ENOSPC / "No space left on device" / Windows "os error 112"
//   network     no connection, DNS, refused, reset, timed out
//   tls         a secure connection couldn't be made (proxy, antivirus)
//   permission  EACCES / "Permission denied" / Windows "Access is denied"
//   other       anything else
// describeSetupFailure(err, ...) turns it into { kind, title, advice,
// details } for the error screen: `details` is the full message with the
// error lines first. No `electron` import.
"use strict";

const { formatBytes } = require("./progress");

const DISK_FULL = [/No space left on device/i, /\bENOSPC\b/, /os error 28\b/, /not enough space on the disk/i, /os error 112\b/, /disk quota exceeded/i, /\bEDQUOT\b/];
const PERMISSION = [/Permission denied/i, /\bEACCES\b/, /os error 13\b/, /Access is denied/i, /os error 5\b/, /Read-only file system/i, /\bEROFS\b/, /os error 30\b/];
const TLS = [/invalid peer certificate/i, /certificate verify failed/i, /UnknownIssuer/, /self[- ]signed certificate/i, /\bCERT_[A-Z_]+\b/, /unable to (get|verify) (local )?issuer certificate/i, /tls handshake/i, /\bSSL\b.*error/i];
const NETWORK = [
  /Network is unreachable/i,
  /\bENETUNREACH\b/,
  /os error 101\b/,
  /Connection refused/i,
  /\bECONNREFUSED\b/,
  /os error 111\b/,
  /Connection reset/i,
  /\bECONNRESET\b/,
  /os error 104\b/,
  /\bEHOSTUNREACH\b/,
  /No route to host/i,
  /os error 113\b/,
  /dns error/i,
  /failed to lookup address/i,
  /Name or service not known/i,
  /Temporary failure in name resolution/i,
  /No such host is known/i,
  /\bENOTFOUND\b/,
  /\bEAI_AGAIN\b/,
  /\bETIMEDOUT\b/,
  /operation timed out/i,
  /connection timed out/i,
  /\bUND_ERR_(CONNECT_TIMEOUT|SOCKET|HEADERS_TIMEOUT|BODY_TIMEOUT)\b/,
  /os error (10051|10054|10060|10061|11001|11004)\b/,
  /Request failed after \d+ retries/i,
  /error sending request/i,
  /fetch failed/i,
  /LocalEntryNotFoundError/, // huggingface_hub: not here yet, and the Hub not reachable
];

const LIBRARY_WARNING = /\[W:onnxruntime:/;

// Every code and message on an error and its causes (fetch wraps the
// socket error in `cause`), as one text to match against.
function errorText(err) {
  const parts = [];
  for (let e = err, depth = 0; e && depth < 5; e = e.cause, depth++) {
    if (typeof e === "string") {
      parts.push(e);
      break;
    }
    if (e.code) parts.push(String(e.code));
    if (e.message) parts.push(String(e.message));
  }
  // Not a library's warnings: ONNX Runtime says "Permission denied" when it
  // can't look for a graphics card, which stops nothing, and hid the cause.
  return parts.join("\n").split("\n").filter((line) => !LIBRARY_WARNING.test(line)).join("\n");
}

/** @param {any} err */
function classifySetupError(err) {
  if (err && err.code === "KOTOBA_NO_SPACE") return "no_space";
  const text = errorText(err);
  const any = (res) => res.some((re) => re.test(text));
  // The disk first: a full disk mid-download can also break the request.
  if (any(DISK_FULL)) return "disk_full";
  if (any(PERMISSION)) return "permission";
  if (any(TLS)) return "tls";
  if (any(NETWORK)) return "network";
  return "other";
}

// uv's error lines ("error: ...", "Caused by: ...", "× ...", "├─▶ ...",
// "╰─▶ ...") and any line naming an OS error, moved before the rest, so
// the cause isn't at the end of the download list.
const ERROR_LINE = /^\s*(error|Caused by|×|├─▶|╰─▶|│)|\(os error \d+\)|\bE[A-Z]{3,}\b|failed/i;
const DOWNLOAD_LINE = /^\s*(Downloading|Downloaded|Prepared|Resolved|Installed|Uninstalled|Audited|Building|Built|\+|-)\b/;

function errorLinesFirst(text) {
  const lines = String(text || "").split("\n");
  const first = [];
  const rest = [];
  for (const line of lines) (ERROR_LINE.test(line) && !DOWNLOAD_LINE.test(line) ? first : rest).push(line);
  if (!first.length) return lines.join("\n");
  const restText = rest.join("\n").trim();
  return restText ? `${first.join("\n")}\n\n${restText}` : first.join("\n");
}

const KEPT = "What's already downloaded is kept";

/**
 * @param {any} err  what install() threw
 * @param {{ dir?: string, needBytes?: number }} [where]  the runtime folder and what setup needs there
 * @returns {{ kind: string, title: string, advice: string, details: string }}
 */
function describeSetupFailure(err, { dir = "", needBytes = 0 } = {}) {
  const kind = classifySetupError(err);
  const message = err && err.message ? String(err.message) : String(err);
  const details = errorLinesFirst(message);
  const folder = (err && err.dir) || dir;
  const inFolder = folder ? ` in ${folder}` : "";
  const need = (err && err.needBytes) || needBytes;
  switch (kind) {
    case "no_space":
      return {
        kind,
        title: "Not enough free space",
        advice: `Kotoba needs about ${formatBytes(err.needBytes)} for setup${inFolder}; that disk has ${formatBytes(err.freeBytes)} free. Free up space, then Retry.`,
        details,
      };
    case "disk_full":
      return {
        kind,
        title: "The disk is full",
        advice: `${need ? `Kotoba needs about ${formatBytes(need)} free${inFolder} for setup` : `There's no free space left${inFolder}`}. Free up space, then Retry: what's already downloaded is kept.`,
        details,
      };
    case "network":
      return {
        kind,
        title: "No internet connection",
        advice: `Kotoba couldn't reach the download server. ${KEPT}, so Retry when you're back online continues from where it stopped.`,
        details,
      };
    case "tls":
      return {
        kind,
        title: "Couldn't make a secure connection",
        advice: `The download server's certificate couldn't be checked; a proxy, firewall or antivirus may be in the way. ${KEPT}: Retry once that's sorted.`,
        details,
      };
    case "permission":
      return {
        kind,
        title: "Kotoba can't write its files",
        advice: `Permission was denied${inFolder}. Check that this folder belongs to you and isn't read-only, then Retry.`,
        details,
      };
    default:
      return {
        kind,
        title: "Setup couldn't finish",
        advice: `${KEPT}, so Retry continues from where it stopped.`,
        details,
      };
  }
}

// What main.js's fail() gets for a failed setup: the headline, and the
// advice and details both separately (the start-error screen, #244) and
// together in `detail` ("advice\n\ndetails", which the setup popup and
// older screens split at the first blank line).
/** @param {any} err @param {{ dir?: string, needBytes?: number }} [where] */
function setupFailScreen(err, where = {}) {
  const d = describeSetupFailure(err, where);
  return { text: d.title, detail: d.details ? `${d.advice}\n\n${d.details}` : d.advice, advice: d.advice, details: d.details, kind: d.kind };
}

module.exports = { classifySetupError, describeSetupFailure, errorLinesFirst, setupFailScreen };
