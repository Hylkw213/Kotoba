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
// too. Finished ones are listed as well, as a short export can start and end
// between two ticks; those that were there at the first look are left alone,
// so old exports never flood the phone.
//
// Delivery: the api deletes the computer's copy once `delivered` reaches it,
// so that is held back while another paired phone still has to get the file
// (`noteDelivered`), and sent from here when that phone is out of the picture.
"use strict";

const nodeFs = require("node:fs");
const path = require("node:path");

const { ensureDir, writePrivate } = require("./identity");

const TERMINAL_BAD = new Set(["failed", "cancelled"]);

// apiGet(pathname) -> Promise<{status, json}>; onDone(deviceId, jobId) ->
// Promise (rejects with .code like sendToPhone does); emit(evt); afterTick()
// -> Promise, run at the end of every poll round (the service withdraws
// inbox items whose export was deleted); waitingIn(jobId) -> the paired
// devices with the export in their inbox; sendDelivered(jobId) -> Promise of
// true once the api was told everyone has it.
function createExportWatcher({ phoneDir, fs = nodeFs, apiGet, onDone, afterTick = null, deviceIds = null, waitingIn = /** @type {(jobId: string) => string[]} */ (() => []), sendDelivered = null, emit = /** @type {(event: Record<string, any>) => void} */ (() => {}), intervalMs = 10000, setTimer = setInterval, clearTimer = clearInterval }) {
  const file = path.join(phoneDir, "watched-exports.json");
  let items = null; // [{deviceId, jobId, docId, title, format, status, progress, stage, message}]
  let timer = null;
  let ticking = null;
  let stopped = false;
  const delivered = new Map(); // jobId -> Set(deviceId) that confirmed while another phone still waits
  // Job ids of every export noticed so far; null before the first look with a
  // phone paired. Kept in a file: one made just before Kotoba closed is new
  // when it opens again.
  const seenFile = path.join(phoneDir, "seen-exports.json");
  let seen = readSeen();

  function readSeen() {
    try {
      const ids = JSON.parse(fs.readFileSync(seenFile, "utf8"));
      return Array.isArray(ids) ? new Set(ids.filter((x) => typeof x === "string")) : null;
    } catch {
      return null;
    }
  }

  function saveSeen(next) {
    if (next === seen || (next && seen && next.size === seen.size && [...next].every((x) => seen.has(x)))) return;
    seen = next;
    try {
      ensureDir(fs, phoneDir);
      if (seen) writePrivate(fs, seenFile, JSON.stringify([...seen]));
      else fs.rmSync(seenFile, { force: true });
    } catch {} // then only until Kotoba closes
  }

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

  // Never throws (a full disk): the list then lives until Kotoba closes, and
  // the polling goes on.
  function save() {
    const list = load();
    try {
      ensureDir(fs, phoneDir);
      writePrivate(fs, file, JSON.stringify(list, null, 2));
    } catch {}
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
      drop(w);
      emit({ type: "export-finished", deviceId: w.deviceId, jobId: w.jobId, status: "done" });
    }
  }

  async function discover() {
    if (!deviceIds) return;
    const ids = deviceIds();
    if (!ids.length) {
      saveSeen(null); // what is made until a phone pairs isn't for that phone
      return;
    }
    let res;
    try {
      // Deliberately no ?partial=true: partial (chapter) exports are never
      // pushed to the phones automatically.
      res = await apiGet("/api/exports?status=pending,running,done");
    } catch {
      return;
    }
    if (res.status !== 200 || !Array.isArray(res.json)) return;
    const list = load();
    let changed = false;
    const before = seen;
    const next = new Set(); // only the ones still there: the rest won't come back
    for (const x of res.json) {
      if (!x || typeof x.job_id !== "string" || typeof x.doc_id !== "string") continue;
      next.add(x.job_id);
      if (x.status === "done" && (!before || before.has(x.job_id))) continue;
      for (const deviceId of ids) {
        if (list.some((w) => w.deviceId === deviceId && w.jobId === x.job_id)) continue;
        list.push({ deviceId, jobId: x.job_id, docId: x.doc_id, title: x.title || null, format: x.format || null, status: x.status === "running" ? "running" : "pending", progress: typeof x.progress === "number" ? x.progress : 0, stage: null, message: null });
        changed = true;
      }
    }
    if (changed) save();
    for (const w of list) next.add(w.jobId); // asked for while the list was on its way
    saveSeen(next);
  }

  // The paired phones that still have to get this file: it waits in their
  // inbox, or is about to be put there.
  function stillWaiting(jobId) {
    const paired = new Set(deviceIds ? deviceIds() : []);
    const has = delivered.get(jobId) || new Set();
    const waiting = new Set([...waitingIn(jobId), ...load().filter((w) => w.jobId === jobId).map((w) => w.deviceId)]);
    return [...waiting].filter((d) => paired.has(d) && !has.has(d));
  }

  // The phone a file was held back for was removed, or didn't want it: no
  // phone will confirm it any more, so the computer's copy would stay.
  async function settleDelivered() {
    if (!sendDelivered) return;
    for (const jobId of [...delivered.keys()]) {
      if (stillWaiting(jobId).length) continue;
      try {
        if (await sendDelivered(jobId)) delivered.delete(jobId);
      } catch {} // api down: next tick
    }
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
        if (!stopped) await settleDelivered();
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
      if (seen) saveSeen(new Set([...seen, jobId])); // for the phone that asked only
      schedule();
    },
    // The phone confirmed it saved the file. True when the api's `delivered`
    // (which deletes the PC copy) should now be forwarded: no other paired
    // phone still has to get it. With one paired phone: its first confirm.
    noteDelivered(deviceId, jobId) {
      if (!delivered.has(jobId)) delivered.set(jobId, new Set());
      delivered.get(jobId).add(deviceId);
      if (stillWaiting(jobId).length) return false;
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
      // Not the finished ones: the phone reads this as "being made", also when
      // the file can't be queued yet (its book is in the trash).
      return load().filter((w) => w.deviceId === deviceId && w.status !== "done").map((w) => ({ job_id: w.jobId, doc_id: w.docId, title: w.title, format: w.format, status: w.status, progress: w.progress, stage: w.stage, message: w.message, ...(w.chapters && { chapters: w.chapters }) }));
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
