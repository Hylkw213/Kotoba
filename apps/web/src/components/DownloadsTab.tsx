import { useCallback, useEffect, useRef, useState } from "react";
import * as api from "../api/client";
import { globalEventsUrl, subscribeToEvents } from "../api/sse";
import type { StorageAudio, StorageDoc } from "../api/types";
import { useReaderStore } from "../store/reader";
import { CoverThumb } from "./CoverThumb";

/** Polling fallback while the tab is open (synthesis progress changes with
 * no global SSE event); `storage.changed` handles deletions instantly. */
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
 * computer" when the global keep switch is on. */
export function expiryLabel(doc: StorageDoc, keep: boolean, now = Date.now()): string {
  if (keep) return "Kept on this computer";
  if (!doc.expires_at) return "";
  const ms = new Date(doc.expires_at).getTime() - now;
  if (Number.isNaN(ms)) return "";
  const days = Math.ceil(ms / 86_400_000);
  if (days <= 0) return "Removed soon";
  return `Removed in ${days} day${days === 1 ? "" : "s"}`;
}

/** "Downloads" sidebar tab: the synthesized audio stored on this computer,
 * per book (`GET /api/storage/audio`), with a per-book "Delete audio". */
export function DownloadsTab({
  currentDocId,
  onSelect,
}: {
  currentDocId: string | null;
  onSelect: (docId: string) => void;
}) {
  const engines = useReaderStore((s) => s.engines);
  const documents = useReaderStore((s) => s.documents);
  const [data, setData] = useState<StorageAudio | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [confirmId, setConfirmId] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [rowError, setRowError] = useState<{ id: string; message: string } | null>(null);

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
    const sub = subscribeToEvents(globalEventsUrl(), { "storage.changed": scheduleRefresh });
    const interval = setInterval(scheduleRefresh, REFRESH_MS);
    return () => {
      mounted.current = false;
      sub.close();
      clearInterval(interval);
      if (timer.current) clearTimeout(timer.current);
      timer.current = null;
    };
  }, [refresh, scheduleRefresh]);

  async function handleDelete(docId: string): Promise<void> {
    setDeletingId(docId);
    setRowError(null);
    try {
      await api.deleteDocAudio(docId);
      setConfirmId(null);
      await refresh();
    } catch (err) {
      const status = (err as { status?: number })?.status;
      setRowError({
        id: docId,
        message:
          status === 409
            ? "Stop playback first"
            : err instanceof Error
              ? err.message
              : String(err),
      });
      setConfirmId(null);
    } finally {
      if (mounted.current) setDeletingId(null);
    }
  }

  /** Display name only; no raw voice ids ("af_heart") in the UI. */
  function voiceName(engineId: string, voiceId: string): string | null {
    const voice = engines.find((e) => e.id === engineId)?.voices?.find((v) => v.id === voiceId);
    return voice?.name ?? null;
  }

  if (!data) {
    return (
      <div className="library-panel">
        <p className="library-tab-message">{loadError ?? "Loading…"}</p>
      </div>
    );
  }

  return (
    <div className="library-panel">
      {data.docs.length === 0 ? (
        <p className="library-tab-message">No audio stored on this computer.</p>
      ) : (
        <>
          <p className="downloads-total">{formatBytes(data.total_bytes)} on this computer</p>
          <ul className="downloads-list">
            {data.docs.map((doc) => {
              const expiry = expiryLabel(doc, data.keep_synthesized_audio);
              const hasCover = documents.find((d) => d.id === doc.doc_id)?.has_cover ?? false;
              return (
                <li
                  key={doc.doc_id}
                  className={`downloads-item${doc.doc_id === currentDocId ? " active" : ""}`}
                >
                  <div className="downloads-cover">
                    <CoverThumb docId={doc.doc_id} src={api.docCoverUrl(doc.doc_id)} hasCover={hasCover} />
                  </div>
                  <div className="downloads-body">
                    <button
                      type="button"
                      className="downloads-title"
                      title={doc.title}
                      onClick={() => onSelect(doc.doc_id)}
                    >
                      {doc.title}
                    </button>
                    {doc.voices.map((v) => {
                      const pct =
                        v.chunks_total > 0
                          ? Math.round((v.chunks_ready / v.chunks_total) * 100)
                          : 0;
                      const progress =
                        v.chunks_ready <= 0
                          ? "Audio not made yet"
                          : pct >= 100
                            ? "Audio ready"
                            : `${pct}% of audio made`;
                      const name = voiceName(v.engine_id, v.voice_id);
                      return (
                        <div key={`${v.engine_id}/${v.voice_id}`} className="downloads-meta">
                          {name ? `${name} · ${progress}` : progress}
                        </div>
                      );
                    })}
                    <div className="downloads-meta">
                      {formatBytes(doc.total_bytes)}
                      {expiry && ` · ${expiry}`}
                    </div>
                    {doc.exports_bytes > 0 && (
                      <div className="downloads-note">includes m4b export</div>
                    )}
                    {rowError?.id === doc.doc_id && (
                      <div className="downloads-error" role="alert">
                        {rowError.message}
                      </div>
                    )}
                    {confirmId === doc.doc_id ? (
                      <div className="downloads-confirm">
                        Delete audio?{" "}
                        <button
                          type="button"
                          className="downloads-confirm-yes"
                          disabled={deletingId === doc.doc_id}
                          onClick={() => void handleDelete(doc.doc_id)}
                        >
                          Yes
                        </button>
                        <button
                          type="button"
                          className="downloads-confirm-no"
                          onClick={() => setConfirmId(null)}
                        >
                          No
                        </button>
                      </div>
                    ) : (
                      <button
                        type="button"
                        className="downloads-delete"
                        onClick={() => {
                          setRowError(null);
                          setConfirmId(doc.doc_id);
                        }}
                      >
                        Delete audio
                      </button>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
        </>
      )}
    </div>
  );
}
