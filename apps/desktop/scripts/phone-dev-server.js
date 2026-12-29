#!/usr/bin/env node
// Runs the phone companion service (it dials OUT to the phone; no listener)
// without Electron, for end-to-end testing of the phone app against a real api:
//
//   node scripts/phone-dev-server.js --api-socket <path> [--api-token <t>] --data-dir <dir> [--extra-hosts 127.0.0.1,...] [--app-version 9.9.9]
//
// --api-port <n> instead of --api-socket: an api on 127.0.0.1:<n> (the
// maintainer's worktree hub, which isn't in this repo).
//
// --extra-hosts adds hosts to the dialer's sweep (e.g. 127.0.0.1 for the
// phone app running as a Linux Flutter app, `scripts/mobile-linux.sh`).
//
// --app-version is the version it tells the phone (default: this checkout's).
//
// Prints one JSON line on stdout, {"uri": "kotoba-pair:?v=2&..."}, then logs
// status events to stderr; SIGINT/SIGTERM stops it.
"use strict";

const path = require("node:path");
const { PhoneService } = require("../src/phone");

// The link is compiled into the phone app, so its code has to outlive the
// build: a first Android build can take longer than the real app's 5 minutes.
const PAIRING_TTL_MS = 60 * 60 * 1000;

function parseArgs(argv) {
  const out = {};
  for (let i = 0; i < argv.length; i++) {
    if (argv[i].startsWith("--")) out[argv[i].slice(2)] = argv[++i];
  }
  return out;
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  if (!(args["api-socket"] || args["api-port"]) || !args["data-dir"]) {
    console.error("usage: phone-dev-server.js --api-socket <path> | --api-port <n> [--api-token <t>] --data-dir <dir> [--extra-hosts h1,h2]");
    process.exit(2);
  }
  const apiSocket = args["api-port"] ? { host: "127.0.0.1", port: Number(args["api-port"]) } : args["api-socket"];
  const phone = new PhoneService({ userDataDir: args["data-dir"], apiSocket, apiToken: args["api-token"], extraHosts: (args["extra-hosts"] || "").split(",").filter(Boolean), pairingTtlMs: PAIRING_TTL_MS, appVersion: args["app-version"] ?? require("../package.json").version, samplesDirs: [path.join(__dirname, "..", "..", "web", "public", "voice-samples")] });
  phone.on("status", (evt) => {
    console.error(`[phone] ${JSON.stringify(evt)}`);
    // An app that was paired already never uses the code: drop it, or the
    // dialer keeps sweeping the network for a new phone until it expires.
    if (evt.type === "connected" && phone.listDevices().some((d) => d.id === evt.deviceId)) phone.cancelPairing();
  });
  const { uri } = await phone.createPairing();
  console.log(JSON.stringify({ uri }));

  // The phone service's timers are unref'd (right for Electron, which has its
  // own event loop); without a ref'd handle node exits as soon as the phone's
  // sockets close (e.g. app backgrounded), taking the dev server with it.
  setInterval(() => {}, 1 << 30);

  let stopping = false;
  const stop = async () => {
    if (stopping) return;
    stopping = true;
    await phone.stop().catch(() => {});
    process.exit(0);
  };
  for (const sig of ["SIGINT", "SIGTERM"]) process.on(sig, stop);
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
