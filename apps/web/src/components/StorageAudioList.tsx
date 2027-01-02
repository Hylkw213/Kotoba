import { useCallback, useEffect, useRef, useState } from "react";
import * as api from "../api/client";
import { globalEventsUrl, subscribeToEvents } from "../api/sse";
import type { StorageAudio } from "../api/types";
import { useReaderStore } from "../store/reader";
import { formatBytes } from "../lib/format";
import { deletableAudio } from "../lib/recording";
import { Button, EmptyState, ErrorText, InlineConfirm, ItemRow } from "../ui";

/** While a book is being prepared storage changes with no event, so it is
 * re-read on a slow safety net (`storage.changed` covers deletions at once). */
const REFRESH_MS = 30_000;
const THROTTLE_MS = 1_500;

/** Settings → Storage: the audio kept on this computer, per book,
 * until it is deleted here. "Delete audio" asks inline before it runs. */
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
  const away = data.docs.filter((d) => d.away).length;
  // The total counts exported files too, which this list doesn't show.
  const exportsBytes = data.docs.reduce((n, d) => n + d.exports_bytes, 0);

  return (
    <div className="storage-audio">
      <p className="storage-audio-total">
        {formatBytes(data.total_bytes)} on this computer
        {exportsBytes > 0 && ` (${formatBytes(exportsBytes)} of it exported audiobooks)`}
      </p>
      {loadError && (
        <ErrorText as="div" className="settings-error">
          {loadError}
        </ErrorText>
      )}
      {docs.length === 0 ? (
        <EmptyState>
          {away > 0
            ? `The audio of ${away === 1 ? "1 book" : `${away} books`} is on a drive that isn’t connected.`
            : "No audio is stored on this computer."}
        </EmptyState>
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
              : deletableAudio(d) === 0
              ? "Audiobook read by a person"
              : "Audio made while listening";
            return (
              <ItemRow
                key={d.doc_id}
                className="storage-audio-row"
                data-doc-id={d.doc_id}
                title={d.title}
                tip={d.title}
                meta={detail}
                trailing={
                  <>
                    <span className="storage-audio-size">{formatBytes(d.audio_bytes)}</span>
                    {confirmId === d.doc_id ? (
                      <InlineConfirm
                        className="storage-audio-confirm"
                        label={`Delete audio for ${d.title}`}
                        confirmLabel="Delete"
                        onConfirm={() => void deleteAudio(d.doc_id)}
                        onCancel={() => setConfirmId(null)}
                      >
                        Delete audio? You can prepare it again later.
                      </InlineConfirm>
                    ) : deletableAudio(d) > 0 && (
                      <Button aria-label={`Delete audio for ${d.title}`} onClick={() => setConfirmId(d.doc_id)}>
                        Delete audio
                      </Button>
                    )}
                  </>
                }
              >
                {rowError?.id === d.doc_id && <ErrorText as="span">{rowError.message}</ErrorText>}
              </ItemRow>
            );
          })}
        </ul>
      )}
    </div>
  );
}
