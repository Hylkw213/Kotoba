// Desktop -> phone "Send to phone" queue: per device, persisted in
// <phoneDir>/inbox.json (0600), served to the phone by a long-poll
// (GET /phone/v1/inbox) and cleared by acks. No `electron` import.
"use strict";

const crypto = require("node:crypto");
const nodeFs = require("node:fs");
const path = require("node:path");

const { ensureDir, writePrivate } = require("./identity");

/** @param {{ phoneDir: string, fs?: typeof nodeFs, now?: () => number, randomId?: () => string }} options */
function createInbox({ phoneDir, fs = nodeFs, now = () => Date.now(), randomId = () => crypto.randomBytes(12).toString("hex") }) {
  const file = path.join(phoneDir, "inbox.json");
  let data = null; // { [deviceId]: item[] }
  const waiters = new Map(); // deviceId -> Set<{resolve, timer}>

  function load() {
    if (data) return data;
    try {
      const parsed = JSON.parse(fs.readFileSync(file, "utf8"));
      data = {};
      // Anything that isn't an item is left out: it would fail every poll.
      for (const [deviceId, items] of Object.entries(parsed && typeof parsed === "object" ? parsed : {})) {
        if (Array.isArray(items)) data[deviceId] = items.filter((i) => i && typeof i.id === "string" && typeof i.export_id === "string");
      }
    } catch {
      data = {};
    }
    return data;
  }

  function save() {
    const d = load();
    for (const k of Object.keys(d)) if (!d[k].length) delete d[k];
    try {
      ensureDir(fs, phoneDir);
      writePrivate(fs, file, JSON.stringify(d, null, 2));
    } catch {} // a full disk: the phone still gets it, until Kotoba closes
  }

  const list = (deviceId) => (load()[deviceId] || []).map((i) => ({ ...i }));

  function wake(deviceId) {
    const set = waiters.get(deviceId);
    if (!set) return;
    waiters.delete(deviceId);
    const items = list(deviceId);
    for (const w of set) {
      clearTimeout(w.timer);
      w.resolve(items);
    }
  }

  // Queues an export for a device; a repeat of a still-pending export is a
  // no-op. Returns the pending count.
  function add(deviceId, { exportId, docId, title, format, sizeBytes, chapters = null }) {
    const d = load();
    const items = (d[deviceId] ||= []);
    if (!items.some((i) => i.export_id === exportId)) {
      items.push({ id: randomId(), export_id: exportId, doc_id: docId, title, format, size_bytes: sizeBytes, ...(chapters && { chapters }), queued_at: new Date(now()).toISOString() });
      save();
      wake(deviceId);
    }
    return items.length;
  }

  function ack(deviceId, ids) {
    const d = load();
    const items = d[deviceId];
    if (!items) return 0;
    const drop = new Set(ids);
    const left = items.filter((i) => !drop.has(i.id));
    d[deviceId] = left;
    save();
    return left.length;
  }

  // Takes an export back from every device's queue (the export or its book
  // was deleted). Returns the ids of the devices that had it.
  function withdraw(exportId) {
    const d = load();
    const touched = [];
    for (const deviceId of Object.keys(d)) {
      const left = d[deviceId].filter((i) => i.export_id !== exportId);
      if (left.length !== d[deviceId].length) {
        d[deviceId] = left;
        touched.push(deviceId);
      }
    }
    if (touched.length) save();
    return touched;
  }

  // Every export id waiting in some device's queue.
  function exportIds() {
    return [...new Set(Object.values(load()).flatMap((items) => items.map((i) => i.export_id)))];
  }

  // Drops a device's queue (revoke) and releases its waiters with nothing.
  function clear(deviceId) {
    const d = load();
    if (d[deviceId]) {
      delete d[deviceId];
      save();
    }
    const set = waiters.get(deviceId);
    waiters.delete(deviceId);
    for (const w of set || []) {
      clearTimeout(w.timer);
      w.resolve([]);
    }
  }

  // Resolves the device's pending items now if any, else after `ms` with [] or
  // as soon as something is queued. Returns { promise, cancel }.
  function wait(deviceId, ms) {
    const items = list(deviceId);
    if (items.length || ms <= 0) return { promise: Promise.resolve(items), cancel() {} };
    let entry;
    const promise = new Promise((resolve) => {
      entry = { resolve, timer: setTimeout(() => finish([]), ms) };
      function finish(v) {
        clearTimeout(entry.timer);
        const set = waiters.get(deviceId);
        if (set) {
          set.delete(entry);
          if (!set.size) waiters.delete(deviceId);
        }
        resolve(v);
      }
      entry.finish = finish;
      if (!waiters.has(deviceId)) waiters.set(deviceId, new Set());
      waiters.get(deviceId).add(entry);
    });
    return { promise, cancel: () => entry.finish([]) };
  }

  // Shutdown: release every long-poll and its timer.
  function close() {
    for (const set of waiters.values()) for (const w of set) w.finish([]);
    waiters.clear();
  }

  return { add, ack, withdraw, exportIds, clear, list, wait, close, pending: (id) => list(id).length };
}

module.exports = { createInbox };
