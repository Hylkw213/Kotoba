// PhoneService: ties identity, devices, pairing, inbox, the request handler
// and the dialer together behind the methods of `window.kotobaDesktop.phone`
// (docs/phone-companion-plan.md, "v2 transport"). The desktop never listens:
// the dialer connects out to the phone. Runs for the app's lifetime once
// main.js starts it (after the api is up). Emits "status" events
// {type: "connected"|"disconnected"|"paired"|"searching"|"inbox"|"error", ...}.
// No `electron` import; main.js wires it to IPC.
"use strict";

const { connectOpts } = require("../endpoint");

const { EventEmitter } = require("node:events");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");

const devicesMod = require("./devices");
const exportWatchMod = require("./exportwatch");
const dialerMod = require("./dialer");
const identityMod = require("./identity");
const inboxMod = require("./inbox");
const pairingMod = require("./pairing");
const qrMod = require("./qr");
const serverMod = require("./server");

const ID_RE = /^[A-Za-z0-9_-]{1,128}$/;

function codedError(code, message) {
  return Object.assign(new Error(message), { code });
}

// Wraps the dialer's host enumeration so `extra` hosts are always swept too
// (whatever the allowed-networks filter says) and always dialed as known.
function withExtraHosts(dialer, extra) {
  const base = dialer.enumerate || ((allowedNets) => require("./hosts").subnetHosts(dialer.interfaces ? dialer.interfaces() : os.networkInterfaces(), allowedNets));
  return { ...dialer, extraHosts: extra, enumerate: (allowedNets) => [...new Set([...extra, ...base(allowedNets)])] };
}

// "127.0.0.1, 10.0.2.2" -> ["127.0.0.1", "10.0.2.2"] (invalid entries dropped).
function parseExtraHosts(value) {
  return String(value || "")
    .split(",")
    .map((h) => h.trim())
    .filter((h) => /^[A-Za-z0-9.:-]{1,253}$/.test(h));
}

class PhoneService extends EventEmitter {
  // userDataDir: Electron's userData (or any dir); the files go in <it>/phone/.
  // `dialer` carries the dialer's injectable parts ({net, tls, timers,
  // interfaces, enumerate, options}).
  /**
   * @param {{
   *   userDataDir: string, apiSocket: any, apiToken: string, desktopName?: string, appVersion?: string,
   *   httpRequest?: typeof http.request, generate?: (desktopId: string) => Promise<{ cert: string, key: string }>,
   *   now?: () => number, closeTimeoutMs?: number, exportPollMs?: number, timeouts?: Record<string, number>,
   *   dialer?: Record<string, any>, extraHosts?: string[], samplesDirs?: string[],
   * }} options
   */
  constructor({ userDataDir, apiSocket, apiToken, desktopName = os.hostname(), appVersion, httpRequest = http.request, generate, now, closeTimeoutMs = 2000, exportPollMs = 10000, timeouts, dialer = {}, extraHosts = [], samplesDirs = [] }) {
    super();
    // Where the shipped voice samples are (first that has the file wins).
    this.samplesDirs = samplesDirs;
    this.phoneDir = path.join(userDataDir, "phone");
    this.apiSocket = apiSocket;
    this.apiToken = apiToken;
    this.desktopName = desktopName;
    // Told to the phone, which compares it with its own. Undefined: left out.
    this.appVersion = appVersion;
    this.httpRequest = httpRequest;
    this.generate = generate;
    this.devices = devicesMod.createDevices({ phoneDir: this.phoneDir, now });
    this.pairing = pairingMod.createPairingStore({ now });
    this.inbox = inboxMod.createInbox({ phoneDir: this.phoneDir, now });
    this.exportWatch = exportWatchMod.createExportWatcher({
      phoneDir: this.phoneDir,
      apiGet: (p) => this._apiGet(p),
      deviceIds: () => this.devices.list().map((d) => d.id),
      onDone: (deviceId, jobId) => this.sendToPhone(deviceId, jobId),
      emit: (evt) => this._emit(evt),
      intervalMs: exportPollMs,
    });
    this.timeouts = timeouts;
    // Dev-only (main.js passes it when not packaged): extra sweep targets, e.g.
    // 127.0.0.1 for an adb-forwarded emulator. KOTOBA_PHONE_EXTRA_HOSTS.
    this.dialerOpts = extraHosts.length ? withExtraHosts(dialer, extraHosts) : dialer;
    this.closeTimeoutMs = closeTimeoutMs;
    this.identity = null;
    this.server = null; // the request handler (server.js)
    this.dialer = null;
    this.chain = Promise.resolve(); // start/stop run strictly one after another
  }

  _queue(fn) {
    const run = this.chain.then(fn);
    this.chain = run.catch(() => {});
    return run;
  }

  _emit(evt) {
    // A phone that drops off is no longer "playing on another device".
    if (evt && evt.type === "disconnected" && evt.deviceId) this._clearNowPlaying(evt.deviceId);
    this.emit("status", evt);
  }

  // Best effort: the api only clears it if this phone is the one that set it.
  _clearNowPlaying(deviceId) {
    try {
      const req = this.httpRequest({ ...connectOpts(this.apiSocket), method: "DELETE", path: "/api/phone/now-playing", headers: { host: "kotoba", authorization: `Bearer ${this.apiToken}`, "x-kotoba-device-id": deviceId, "accept-encoding": "identity" } });
      req.setTimeout(5000, () => req.destroy());
      req.on("error", () => {});
      // The api quitting mid-answer resets the socket: without a listener
      // that is an unhandled "aborted" error in the main process (#206).
      req.on("response", (res) => res.on("error", () => {}).resume());
      req.end();
    } catch {}
  }

  get running() {
    return !!this.dialer;
  }

  // Idempotent. Resolves {desktopId, desktopName, fingerprint}.
  start() {
    return this._queue(() => (this.dialer ? this._info() : this._start()));
  }

  _info() {
    return { desktopId: this.identity.desktopId, desktopName: this.desktopName, fingerprint: this.identity.fingerprint };
  }

  async _start() {
    try {
      this.identity = await identityMod.loadOrCreate({ phoneDir: this.phoneDir, generate: this.generate });
      const emit = (evt) => this._emit(evt);
      this.server = serverMod.createPhoneServer({
        identity: this.identity,
        devices: this.devices,
        pairing: this.pairing,
        inbox: this.inbox,
        exportWatch: this.exportWatch,
        desktopName: this.desktopName,
        appVersion: this.appVersion,
        apiSocket: this.apiSocket,
        apiToken: this.apiToken,
        httpRequest: this.httpRequest,
        timeouts: this.timeouts,
        samplesDirs: this.samplesDirs,
        emit,
      });
      this.dialer = dialerMod.createDialer({
        identity: this.identity,
        devices: this.devices,
        httpServer: this.server.server,
        feed: (socket) => this.server.feed(socket),
        isPairing: () => this.pairing.isActive(),
        emit,
        ...this.dialerOpts,
      });
      this.dialer.start();
      this.exportWatch.start();
      return this._info();
    } catch (err) {
      this._emit({ type: "error", code: err.code || "start_failed", message: err.message });
      throw err;
    }
  }

  // Closes every dialed socket, timer and long-poll; <= closeTimeoutMs.
  stop() {
    return this._queue(() => this._stop());
  }

  async _stop() {
    this.pairing.cancel();
    const { dialer, server } = this;
    this.dialer = null;
    this.server = null;
    this.exportWatch.stop();
    if (!dialer) return;
    dialer.stop();
    server.close();
    this.inbox.close();
  }

  // Resolves {uri, qrDataUrl, expiresAt}; starts the service if needed.
  async createPairing() {
    await this.start();
    const dialer = this.dialer;
    const identity = this.identity;
    const { code, expiresAt } = this.pairing.create();
    let qr;
    try {
      qr = await qrMod.createQr({ desktopId: identity.desktopId, name: this.desktopName, fingerprint: identity.fingerprint, code });
    } catch (err) {
      this.pairing.cancel();
      throw err;
    }
    // stop() may have run during the awaits; never leave a live code behind.
    if (!this.dialer || this.dialer !== dialer) {
      this.pairing.cancel();
      throw codedError("stopped", "Phone service stopped");
    }
    dialer.startPairing();
    return { uri: qr.uri, qrDataUrl: qr.qrDataUrl, expiresAt };
  }

  cancelPairing() {
    this.pairing.cancel();
    if (this.dialer) this.dialer.refresh();
  }

  listDevices() {
    return this.devices.list().map((d) => ({
      id: d.id,
      name: d.name,
      pairedAt: d.paired_at ? Date.parse(d.paired_at) : null,
      lastSeenAt: d.last_seen_at ? Date.parse(d.last_seen_at) : null,
      lastIp: d.last_ip,
      connected: this.dialer ? this.dialer.isConnected(d.id) : false,
    }));
  }

  status() {
    return {
      devices: this.listDevices().map(({ id, name, connected, lastSeenAt, lastIp }) => ({ id, name, connected, lastSeenAt, lastIp })),
      searching: this.dialer ? this.dialer.searching() : false,
    };
  }

  revokeDevice(id) {
    const removed = this.devices.revoke(id);
    this.inbox.clear(id);
    this.exportWatch.removeDevice(id);
    if (this.server) this.server.destroyDeviceSockets(id);
    if (this.dialer) this.dialer.forgetDevice(id);
    return removed;
  }

  _apiGet(pathname) {
    return new Promise((resolve, reject) => {
      const req = this.httpRequest({ ...connectOpts(this.apiSocket), method: "GET", path: pathname, headers: { host: "kotoba", authorization: `Bearer ${this.apiToken}`, "accept-encoding": "identity" } });
      req.setTimeout(10000, () => req.destroy(new Error("api timed out")));
      req.on("error", reject);
      req.on("response", (res) => {
        const chunks = [];
        res.on("data", (c) => chunks.push(c));
        res.on("error", reject);
        res.on("end", () => {
          let json = null;
          try {
            json = JSON.parse(Buffer.concat(chunks).toString("utf8"));
          } catch {}
          resolve({ status: res.statusCode, json });
        });
      });
      req.end();
    });
  }

  // Queues a finished export for the phone's inbox. Resolves {queued: true};
  // rejects with code device_not_found | export_not_found | export_not_ready |
  // api_unreachable.
  async sendToPhone(deviceId, exportId) {
    if (!this.devices.list().some((d) => d.id === deviceId)) throw codedError("device_not_found", "Unknown phone");
    if (typeof exportId !== "string" || !ID_RE.test(exportId)) throw codedError("export_not_found", "Unknown export");
    let job;
    try {
      job = await this._apiGet(`/api/jobs/${exportId}`);
    } catch (err) {
      throw codedError("api_unreachable", `Kotoba api unreachable: ${err.message}`);
    }
    if (job.status === 404 || !job.json || job.json.kind !== "export") throw codedError("export_not_found", "Unknown export");
    if (job.status !== 200) throw codedError("api_unreachable", `Kotoba api answered ${job.status}`);
    if (job.json.status !== "done") throw codedError("export_not_ready", `Export is ${job.json.status}`);
    const docId = job.json.doc_id;
    // format, size and the chapter selection come from the export list item
    // (?partial=true: a chapter export would be missing from the plain list),
    // the title from the document.
    let format = null;
    let sizeBytes = null;
    let chaptersLabel = null;
    try {
      const list = await this._apiGet(`/api/docs/${docId}/exports?partial=true`);
      const item = Array.isArray(list.json) ? list.json.find((x) => x.job_id === exportId) : null;
      if (!item || item.status !== "done") throw codedError("export_not_ready", "Export file is missing");
      format = item.format;
      sizeBytes = item.size_bytes;
      chaptersLabel = item.chapters_label;
    } catch (err) {
      if (err.code) throw err;
      throw codedError("api_unreachable", `Kotoba api unreachable: ${err.message}`);
    }
    let title = "Audiobook";
    try {
      const doc = await this._apiGet(`/api/docs/${docId}`);
      if (doc.status === 200 && doc.json && typeof doc.json.title === "string" && doc.json.title) title = doc.json.title;
    } catch {}
    if (typeof chaptersLabel === "string" && chaptersLabel) title = `${title} - ${chaptersLabel}`; // a partial export names its chapters
    if (!this.devices.list().some((d) => d.id === deviceId)) throw codedError("device_not_found", "Unknown phone"); // revoked meanwhile
    const chapters = typeof chaptersLabel === "string" && chaptersLabel ? chaptersLabel : null;
    const pending = this.inbox.add(deviceId, { exportId, docId, title, format, sizeBytes, chapters });
    this._emit({ type: "inbox", deviceId, pending });
    return { queued: true };
  }
}

module.exports = { PhoneService, parseExtraHosts, withExtraHosts };
