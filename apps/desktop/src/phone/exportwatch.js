// Async exports from the phone: remembers which paired phone started which
// export job ({deviceId, jobId, docId}, persisted in
// <phoneDir>/watched-exports.json, 0600) and polls the api until the job
// finishes. The service reacts: `done` -> sendToPhone (inbox), failed /
// cancelled -> dropped. The timer only runs while something is watched and is
// unref'd. No `electron` import.
//
// Discovery: when `deviceIds` is given, the timer also runs while nothing is
// watched and every tick asks the api for its pending/running export jobs
// (`GET /api/exports`), watching each for every paired device -- so exports
// started in the desktop web UI, or resumed after a restart, reach the phone
// too. Only jobs active when first seen are picked up (finished ones are not
// listed), so old exports never flood the phone.
"use strict";

const nodeFs = require("node:fs");
const path = require("node:path");

const { ensureDir, writePrivate } = require("./identity");

const TERMINAL_BAD = new Set(["failed", "cancelled"]);

// apiGet(pathname) -> Promise<{status, json}>; onDone(deviceId, jobId) ->
// Promise (rejects with .code like sendToPhone does); emit(evt); afterTick()
// -> Promise, run at the end of every poll round (the service withdraws
// inbox items whose export was deleted).
function createExportWatcher({ phoneDir, fs = nodeFs, apiGet, onDone, afterTick = null, deviceIds = null, emit = /** @type {(event: Record<string, any>) => void} */ (() => {}), intervalMs = 10000, setTimer = setInterval, clearTimer = clearInterval }) {
  const file = path.join(phoneDir, "watched-exports.json");
  let items = null; // [{deviceId, jobId, docId, title, format, status, progress, stage, message}]
  let timer = null;
  let ticking = null;
  let stopped = false;
  const queued = new Map(); // jobId -> Set(deviceId) the file was queued to (multi-phone delivery)
  const delivered = new Map(); // jobId -> Set(deviceId) that confirmed

  function load() {
    if (items) return items;
    items = [];
    try {
      const parsed = JSON.parse(fs.readFileSync(file, "utf8"));
      if (Array.isArray(parsed)) {
        for (const w of parsed) {
          if (w && typeof w.deviceId === "string" && typeof w.jobId === "string" && typeof w.docId === "string") {
            items.push({ title: null, format: null, status: "pending", progress: 0, stage: null, message: null, ...w });
          }
        }
      }
    } catch {}
    return items;
  }

  function save() {
    ensureDir(fs, phoneDir);
    writePrivate(fs, file, JSON.stringify(load(), null, 2));
  }

  function schedule() {
    const need = !stopped && (!!deviceIds || load().length > 0);
    if (need && !timer) {
      timer = setTimer(() => void tick(), intervalMs);
      if (timer && timer.unref) timer.unref();
    } else if (!need && timer) {
      clearTimer(timer);
      timer = null;
    }
  }

  function drop(w) {
    const list = load();
    const i = list.indexOf(w);
    if (i >= 0) list.splice(i, 1);
  }

  async function refreshMeta(w, listCache) {
    // format/stage come from the export list, the title from the document.
    try {
      // ?partial=true so a chapter export (invisible in the plain list) still
      // resolves to its format/stage.
      if (!listCache.has(w.docId)) listCache.set(w.docId, (await apiGet(`/api/docs/${w.docId}/exports?partial=true`)).json);
      const list = listCache.get(w.docId);
      const item = Array.isArray(list) ? list.find((x) => x.job_id === w.jobId) : null;
      if (item) {
        if (item.format) w.format = item.format;
        w.chapters = typeof item.chapters_label === "string" ? item.chapters_label : null;
        const stage = item.progress_snapshot && item.progress_snapshot.stage;
        w.stage = typeof stage === "string" ? stage : null;
      }
    } catch {}
    if (!w.title) {
      try {
        const doc = await apiGet(`/api/docs/${w.docId}`);
        if (doc.status === 200 && doc.json && typeof doc.json.title === "string" && doc.json.title) w.title = doc.json.title;
      } catch {}
    }
  }

  async function check(w, listCache) {
    let job;
    try {
      job = await apiGet(`/api/jobs/${w.jobId}`);
    } catch {
      return; // api down: try again next tick
    }
    if (job.status === 404) {
      drop(w);
      return;
    }
    if (job.status !== 200 || !job.json) return;
    const st = job.json.status;
    w.status = typeof st === "string" ? st : w.status;
    if (typeof job.json.progress === "number") w.progress = job.json.progress;
    w.message = typeof job.json.message === "string" ? job.json.message : null;
    await refreshMeta(w, listCache);
    if (TERMINAL_BAD.has(st)) {
      drop(w);
      emit({ type: "export-finished", deviceId: w.deviceId, jobId: w.jobId, status: st });
    } else if (st === "done") {
      try {
        await onDone(w.deviceId, w.jobId);
      } catch (err) {
        if (err && (err.code === "device_not_found" || err.code === "export_not_found")) drop(w);
        return; // not ready yet / api unreachable: retry next tick
      }
      if (!queued.has(w.jobId)) queued.set(w.jobId, new Set());
      queued.get(w.jobId).add(w.deviceId);
      drop(w);
      emit({ type: "export-finished", deviceId: w.deviceId, jobId: w.jobId, status: "done" });
    }
  }

  async function discover() {
    if (!deviceIds) return;
    const ids = deviceIds();
    if (!ids.length) return;
    let res;
    try {
      // Deliberately no ?partial=true: partial (chapter) exports are never
      // pushed to the phones automatically.
      res = await apiGet("/api/exports?status=pending,running");
    } catch {
      return;
    }
    if (res.status !== 200 || !Array.isArray(res.json)) return;
    const list = load();
    let changed = false;
    for (const x of res.json) {
      if (!x || typeof x.job_id !== "string" || typeof x.doc_id !== "string") continue;
      for (const deviceId of ids) {
        if (list.some((w) => w.deviceId === deviceId && w.jobId === x.job_id)) continue;
        list.push({ deviceId, jobId: x.job_id, docId: x.doc_id, title: x.title || null, format: x.format || null, status: x.status === "running" ? "running" : "pending", progress: typeof x.progress === "number" ? x.progress : 0, stage: null, message: null });
        changed = true;
      }
    }
    if (changed) save();
  }

  // One poll round over every watched job. Never overlaps itself.
  function tick() {
    if (ticking) return ticking;
    ticking = (async () => {
      const listCache = new Map();
      try {
        await discover();
        for (const w of [...load()]) {
          if (stopped) break;
          if (!load().includes(w)) continue; // revoked meanwhile
          await check(w, listCache);
        }
        if (afterTick && !stopped) await afterTick().catch(() => {});
      } finally {
        if (load().length || fs.existsSync(file)) save();
        ticking = null;
        schedule();
      }
    })();
    return ticking;
  }

  return {
    // Idempotent: a repeat of a known (device, job) is a no-op.
    add(deviceId, jobId, docId) {
      const list = load();
      if (!list.some((w) => w.deviceId === deviceId && w.jobId === jobId)) {
        list.push({ deviceId, jobId, docId, title: null, format: null, status: "pending", progress: 0, stage: null, message: null });
        save();
      }
      schedule();
    },
    // The phone confirmed it saved the file. Resolves true when the api's
    // `delivered` (which may delete the PC copy) should now be forwarded: no
    // record of who got it (e.g. after a restart), or every still-paired
    // recipient has confirmed. With one paired phone: its first confirm.
    noteDelivered(deviceId, jobId) {
      const q = queued.get(jobId);
      if (!q) return true;
      if (!delivered.has(jobId)) delivered.set(jobId, new Set());
      delivered.get(jobId).add(deviceId);
      const paired = new Set(deviceIds ? deviceIds() : []);
      const waiting = [...q].filter((d) => paired.has(d) && !delivered.get(jobId).has(d));
      if (waiting.length) return false;
      queued.delete(jobId);
      delivered.delete(jobId);
      return true;
    },
    removeDevice(deviceId) {
      const list = load();
      const left = list.filter((w) => w.deviceId !== deviceId);
      if (left.length !== list.length) {
        items = left;
        save();
      }
      schedule();
    },
    list(deviceId) {
      return load().filter((w) => w.deviceId === deviceId).map((w) => ({ job_id: w.jobId, doc_id: w.docId, title: w.title, format: w.format, status: w.status, progress: w.progress, stage: w.stage, message: w.message, ...(w.chapters && { chapters: w.chapters }) }));
    },
    // Reloads the persisted list and starts polling if needed.
    start() {
      stopped = false;
      items = null;
      load();
      schedule();
      if (deviceIds) void tick();
    },
    stop() {
      stopped = true;
      if (timer) clearTimer(timer);
      timer = null;
    },
    tick,
    isPolling: () => !!timer,
  };
}

module.exports = { createExportWatcher };
