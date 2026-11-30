import { useCallback, useEffect, useRef, useState } from "react";
import * as api from "../api/client";
import { globalEventsUrl, subscribeToEvents } from "../api/sse";
import type { StorageAudio, StorageDoc } from "../api/types";
import { useReaderStore } from "../store/reader";

/** While a book is being prepared storage changes with no event, so it is
 * re-read on a slow safety net (`storage.changed` covers deletions at once). */
const REFRESH_MS = 30_000;
const THROTTLE_MS = 1_500;

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let v = bytes / 1024;
  let i = 0;
  while (v >= 1000 && i < units.length - 1) {
    v /= 1024;
    i++;
  }
  return `${v.toFixed(v < 10 ? 1 : 0)} ${units[i]}`;
}

/** "Removed in N days" / "Removed soon" from `expires_at`, or "Kept on this
 * computer" when the global keep switch is on. Empty for prepared audio,
 * which never expires. */
export function expiryLabel(doc: StorageDoc, keep: boolean, now = Date.now()): string {
  if (keep) return "Kept on this computer";
  if (!doc.expires_at) return "";
  const ms = new Date(doc.expires_at).getTime() - now;
  if (Number.isNaN(ms)) return "";
  const days = Math.ceil(ms / 86_400_000);
  if (days <= 0) return "Removed soon";
  return `Removed in ${days} day${days === 1 ? "" : "s"}`;
}

/** Settings → Storage: the audio kept on this computer, per book. Prepared
 * books are kept for good; audio made while listening expires. "Delete
 * audio" asks inline before it runs. */
export function StorageAudioList() {
  const [data, setData] = useState<StorageAudio | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [confirmId, setConfirmId] = useState<string | null>(null);
  const [rowError, setRowError] = useState<{ id: string; message: string } | null>(null);

  const queueItems = useReaderStore((s) => s.generation?.items);

  const lastFetch = useRef(0);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const mounted = useRef(true);

  const refresh = useCallback(async () => {
    lastFetch.current = Date.now();
    try {
      const next = await api.getStorageAudio();
      if (!mounted.current) return;
      setData(next);
      setLoadError(null);
    } catch (err) {
      if (!mounted.current) return;
      setLoadError(err instanceof Error ? err.message : String(err));
    }
  }, []);

  // Throttled: bursts of events collapse into one trailing fetch.
  const scheduleRefresh = useCallback(() => {
    if (timer.current) return;
    const wait = Math.max(0, lastFetch.current + THROTTLE_MS - Date.now());
    timer.current = setTimeout(() => {
      timer.current = null;
      void refresh();
    }, wait);
  }, [refresh]);

  useEffect(() => {
    mounted.current = true;
    void refresh();
    const sub = subscribeToEvents(globalEventsUrl(), {
      "storage.changed": scheduleRefresh,
      "generation.queue": scheduleRefresh,
    });
    const interval = setInterval(scheduleRefresh, REFRESH_MS);
    return () => {
      mounted.current = false;
      sub.close();
      clearInterval(interval);
      if (timer.current) clearTimeout(timer.current);
      timer.current = null;
    };
  }, [refresh, scheduleRefresh]);

  async function deleteAudio(docId: string): Promise<void> {
    setRowError(null);
    setConfirmId(null);
    try {
      await api.deleteDocAudio(docId);
      await refresh();
    } catch (err) {
      if (!mounted.current) return;
      const status = (err as { status?: number })?.status;
      setRowError({
        id: docId,
        message: status === 409 ? "Stop playback first" : err instanceof Error ? err.message : String(err),
      });
    }
  }

  if (!data) return <p className="settings-loading">{loadError ?? "Loading…"}</p>;

  const docs = data.docs.filter((d) => d.audio_bytes > 0);
  const keep = data.keep_synthesized_audio ?? false;

  return (
    <div className="storage-audio">
      <p className="storage-audio-total">{formatBytes(data.total_bytes)} on this computer</p>
      {loadError && (
        <div className="settings-error" role="alert">
          {loadError}
        </div>
      )}
      {docs.length === 0 ? (
        <p className="storage-audio-empty">No audio is stored on this computer.</p>
      ) : (
        <ul className="storage-audio-list">
          {docs.map((d) => {
            const queued = queueItems?.find((i) => i.doc_id === d.doc_id);
            const prepared = !!d.downloaded;
            // A book still in the queue is only partly prepared.
            const pct =
              queued && Number.isFinite(queued.fraction)
                ? Math.max(0, Math.min(100, Math.floor(queued.fraction * 100)))
                : null;
            const detail = queued
              ? pct == null
                ? "In the queue"
                : `In the queue · ${pct}% prepared`
              : prepared
              ? "Prepared"
              : ["Audio made while listening", expiryLabel(d, keep)].filter(Boolean).join(" · ");
            return (
              <li key={d.doc_id} className="storage-audio-row" data-doc-id={d.doc_id}>
                <div className="storage-audio-info">
                  <span className="storage-audio-title" title={d.title}>
                    {d.title}
                  </span>
                  <span className="storage-audio-detail">{detail}</span>
                  {rowError?.id === d.doc_id && (
                    <span className="settings-error" role="alert">
                      {rowError.message}
                    </span>
                  )}
                </div>
                <span className="storage-audio-size">{formatBytes(d.audio_bytes)}</span>
                {confirmId === d.doc_id ? (
                  <span className="storage-audio-confirm" role="group" aria-label={`Delete audio for ${d.title}`}>
                    <span className="storage-audio-question">Delete audio? You can prepare it again later.</span>
                    <button type="button" className="storage-audio-btn storage-audio-danger" onClick={() => void deleteAudio(d.doc_id)}>
                      Delete
                    </button>
                    <button type="button" className="storage-audio-btn" onClick={() => setConfirmId(null)}>
                      Cancel
                    </button>
                  </span>
                ) : (
                  <button
                    type="button"
                    className="storage-audio-btn"
                    aria-label={`Delete audio for ${d.title}`}
                    onClick={() => setConfirmId(d.doc_id)}
                  >
                    Delete audio
                  </button>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
