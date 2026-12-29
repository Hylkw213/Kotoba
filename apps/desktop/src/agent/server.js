// What coding agents and scripts reach Kotoba through (ADR 55): an http server
// on a unix socket of its own, agent.sock, next to the api's. The `kotoba`
// command (agent/kotoba.py) talks to it. It passes an exact list of routes on
// to the api with the launch token added; the caller never gets the token, and
// everything else is a 404. Looking things up (GET) always works, changing them
// only when the user allowed it (./index.js). The folder is 0700, so only this user's programs
// can connect.
// No `electron` import.
"use strict";

const fs = require("node:fs");
const http = require("node:http");

const { requestOverSocket } = require("../scheme");

const MAX_BODY_BYTES = 256 * 1024;
const TIMEOUT_MS = 170 * 1000; // a voice change moves the book's audio first

const ID = "[A-Za-z0-9_-]{1,128}";
const DOC_SETTINGS = new RegExp(`^/api/docs/${ID}/settings$`);
/** @type {[string, RegExp][]} */
const ALLOWLIST = [
  ["GET", /^\/api\/docs$/],
  ["PATCH", new RegExp(`^/api/docs/${ID}/details$`)],
  ["PATCH", DOC_SETTINGS],
  ["GET", /^\/api\/collections$/],
  ["POST", /^\/api\/collections$/],
  ["PUT", /^\/api\/collections\/order$/],
  ["PATCH", new RegExp(`^/api/collections/${ID}$`)],
  ["DELETE", new RegExp(`^/api/collections/${ID}$`)],
  ["PUT", new RegExp(`^/api/collections/${ID}/items/${ID}$`)],
  ["DELETE", new RegExp(`^/api/collections/${ID}/items/${ID}$`)],
  ["GET", /^\/api\/generation$/],
  ["POST", /^\/api\/generation\/queue\/batch$/],
  ["PUT", /^\/api\/generation\/paused$/],
  ["DELETE", new RegExp(`^/api/generation/queue/${ID}$`)],
  ["GET", /^\/api\/engines$/],
  ["GET", /^\/api\/settings$/],
  ["PUT", /^\/api\/settings$/],
];

// The settings that may be written: none that move, rename or delete files
// (the library folder, a folder per collection, "Listen only").
const SETTINGS = new Set([
  "default_engine_id",
  "default_voice_id",
  "default_speed",
  "default_skip_captions",
  "default_skip_footnotes",
  "default_skip_tables",
  "default_skip_front_matter",
  "default_skip_references",
  "skip_credits",
  "start_at_body",
  "auto_rewind",
  "skip_back_s",
  "skip_forward_s",
  "add_opened_files",
  "keep_earlier_voices",
  "opus_bitrate_kbps",
  "parallel_prepare",
  "vram_reserve_mb",
  "languages_read",
  "preferred_voices",
]);
const BOOK_SETTINGS = new Set(["engine_id", "voice_id", "speed", "finished", "learning"]);

const isAllowed = (method, pathname) => ALLOWLIST.some(([m, re]) => m === method && re.test(pathname));

// The first field of `body` that may not be written here, or null.
function refusedField(pathname, body) {
  const allowed = pathname === "/api/settings" ? SETTINGS : DOC_SETTINGS.test(pathname) ? BOOK_SETTINGS : null;
  if (!allowed) return null;
  return Object.keys(body).find((k) => !allowed.has(k)) ?? null;
}

function sendJson(res, status, body) {
  const data = body === null || body === "" ? "" : JSON.stringify(body);
  res.writeHead(status, { "content-type": "application/json", "content-length": Buffer.byteLength(data) });
  res.end(data);
}

// The parsed body (an object), undefined without one, null when it is
// something else or too big.
async function readBody(req) {
  const chunks = [];
  let size = 0;
  for await (const chunk of req) {
    size += chunk.length;
    if (size <= MAX_BODY_BYTES) chunks.push(chunk);
  }
  if (size > MAX_BODY_BYTES) return null;
  if (!size) return undefined;
  try {
    const value = JSON.parse(Buffer.concat(chunks).toString("utf8"));
    return value && typeof value === "object" && !Array.isArray(value) ? value : null;
  } catch {
    return null;
  }
}

/** @param {{ apiSocket: () => any, token: string, mayWrite: () => boolean, writeFile: string, request?: typeof requestOverSocket }} options */
function createAgentServer({ apiSocket, token, mayWrite, writeFile, request = requestOverSocket }) {
  async function handle(req, res) {
    const url = URL.parse(req.url, "http://kotoba");
    if (!url) return sendJson(res, 400, { detail: "Bad address" });
    const { pathname } = url;
    const body = await readBody(req);
    // For `kotoba status`.
    if (req.method === "GET" && pathname === "/api/agent/access") return sendJson(res, 200, { write: mayWrite(), file: writeFile });
    if (!isAllowed(req.method, pathname)) return sendJson(res, 404, { detail: "Kotoba doesn't allow this from outside the app" });
    if (req.method !== "GET" && !mayWrite()) {
      return sendJson(res, 403, { detail: `Changing things is off. The user can turn it on: put {"write": true} in ${writeFile}. It counts at once.`, write: false });
    }
    if (body === null) return sendJson(res, 400, { detail: "The request has to be a JSON object" });
    const field = body && req.method !== "GET" ? refusedField(pathname, body) : null;
    if (field) return sendJson(res, 403, { detail: `${field} can only be changed in the app itself` });
    const socketPath = apiSocket();
    if (!socketPath) return sendJson(res, 503, { detail: "Kotoba is still starting. Try again in a moment." });
    let answer;
    try {
      answer = await request(socketPath, { method: req.method, path: pathname, token, json: body, timeoutMs: TIMEOUT_MS, headers: { "x-kotoba-client": "cli" } });
    } catch (err) {
      return sendJson(res, 502, { detail: `Kotoba stopped answering (${err.code || err.message}). Check whether the last change was made.` });
    }
    sendJson(res, answer.status, answer.body);
  }

  const server = http.createServer((req, res) => {
    handle(req, res).catch(() => {
      if (!res.headersSent) sendJson(res, 500, { detail: "Internal error" });
      else res.destroy();
    });
  });

  return {
    // Only one Kotoba runs at a time (main.js's single-instance lock), so a
    // socket already there was left by a crash.
    listen(sock) {
      return new Promise((/** @type {(v?: any) => void} */ resolve, reject) => {
        fs.rmSync(sock, { force: true });
        server.once("error", reject);
        server.listen(sock, () => {
          server.off("error", reject);
          fs.chmodSync(sock, 0o600);
          resolve();
        });
      });
    },
    close() {
      return new Promise((/** @type {(v?: any) => void} */ resolve) => {
        server.close(() => resolve()); // also removes the socket
        server.closeAllConnections();
      });
    },
  };
}

module.exports = { createAgentServer, isAllowed, SETTINGS };
