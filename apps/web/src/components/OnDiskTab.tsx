/** "Storage" (sidebar > Library): which books have audio on this
 * computer and how much of each, so it's clear what is ready to listen to
 * and what isn't. Three sections:
 *
 * - Ready: every part prepared with some voice.
 * - Partly prepared: prepared in part (in the queue, or stopped).
 * - Made while listening: a few parts from playing the book; this audio
 *   expires (Settings > Storage), prepared books don't.
 *
 * Each row names the voice (and voice model) the audio was made with, its
 * size, and offers "Delete audio". Data: `GET /api/storage/audio`, refreshed
 * on `storage.changed` / `generation.queue` and every 30 s while books are
 * being prepared. Settings > Storage keeps its compact list. */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import * as api from "../api/client";
import { globalEventsUrl, subscribeToEvents } from "../api/sse";
import type { Document, Engine, StorageAudio, StorageDoc, StorageVoice } from "../api/types";
import { useReaderStore } from "../store/reader";
import { Row, SectionHeader } from "./QueueTab";
import { expiryLabel, formatBytes } from "./StorageAudioList";

const REFRESH_MS = 30_000;
const THROTTLE_MS = 1_500;

export type DiskGroup = "ready" | "partial" | "listening";

export interface DiskBook {
  doc: StorageDoc;
  group: DiskGroup;
  /** The voice to describe the book by: a complete one, else the one with
   * the most parts. */
  main: StorageVoice | null;
  /** 0..1 of the main voice's parts. */
  fraction: number;
}

function complete(v: StorageVoice): boolean {
  return v.chunks_total > 0 && v.chunks_ready >= v.chunks_total;
}

/** Sorts the books with audio into the three sections (exported for tests). */
export function classify(docs: StorageDoc[], queuedIds: Set<string>): DiskBook[] {
  return docs
    .filter((d) => d.audio_bytes > 0)
    .map((doc) => {
      const voices = [...doc.voices].sort((a, b) => b.chunks_ready - a.chunks_ready);
      const main = voices.find(complete) ?? voices[0] ?? null;
      const fraction = main && main.chunks_total > 0 ? Math.min(1, main.chunks_ready / main.chunks_total) : 0;
      const group: DiskGroup =
        main && complete(main) ? "ready" : doc.downloaded || queuedIds.has(doc.doc_id) ? "partial" : "listening";
      return { doc, group, main, fraction };
    });
}

/** "Kokoro · Heart" from the engines list, falling back to the ids. */
export function voiceLabel(v: StorageVoice, engines: Engine[]): string {
  const engine = engines.find((e) => e.id === v.engine_id);
  const voice = engine?.voices.find((x) => x.id === v.voice_id);
  return `${engine?.display_name ?? v.engine_id} · ${voice?.name ?? v.voice_id}`;
}

export function OnDiskTab({
  header,
  currentDocId,
  onSelect,
}: {
  header: (tools: React.ReactNode) => React.ReactNode;
  currentDocId: string | null;
  onSelect: (docId: string) => void;
}) {
  const [data, setData] = useState<StorageAudio | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [confirmId, setConfirmId] = useState<string | null>(null);
  const [rowError, setRowError] = useState<{ id: string; message: string } | null>(null);
  const documents = useReaderStore((s) => s.documents);
  const engines = useReaderStore((s) => s.engines);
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
      if (mounted.current) setLoadError(err instanceof Error ? err.message : String(err));
    }
  }, []);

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

  const byId = useMemo(() => new Map<string, Document>(documents.map((d) => [d.id, d])), [documents]);
  const queuedIds = useMemo(() => new Set((queueItems ?? []).map((i) => i.doc_id)), [queueItems]);
  const books = useMemo(() => (data ? classify(data.docs, queuedIds) : []), [data, queuedIds]);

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

  const ready = books.filter((b) => b.group === "ready");
  const partial = books.filter((b) => b.group === "partial");
  const listening = books.filter((b) => b.group === "listening");
  const withAudio = new Set(books.map((b) => b.doc.doc_id));
  const notPrepared = documents.filter((d) => !d.deleted_at && !withAudio.has(d.id)).length;
  const keep = data?.keep_synthesized_audio ?? false;

  function row(b: DiskBook) {
    const doc = byId.get(b.doc.doc_id);
    const author = doc?.author ?? "";
    const pct = Math.floor(b.fraction * 100);
    const voices = b.doc.voices.length > 1 ? ` (+${b.doc.voices.length - 1} other ${b.doc.voices.length === 2 ? "voice" : "voices"})` : "";
    const status =
      b.group === "ready"
        ? null // the section heading already says it
        : b.group === "partial"
          ? `${pct}% prepared${queuedIds.has(b.doc.doc_id) ? " · in the queue" : ""}`
          : [`${pct}% made while listening`, expiryLabel(b.doc, keep)].filter(Boolean).join(" · ");
    const meta = [author, b.main ? voiceLabel(b.main, engines) + voices : null, status].filter(Boolean).join(" · ");
    const confirming = confirmId === b.doc.doc_id;
    return (
      <Row
        key={b.doc.doc_id}
        docId={b.doc.doc_id}
        title={b.doc.title}
        meta={meta}
        hasCover={doc?.has_cover ?? false}
        current={b.doc.doc_id === currentDocId}
        onOpen={() => onSelect(b.doc.doc_id)}
        error={rowError?.id === b.doc.doc_id ? rowError.message : null}
        trailing={
          <span className="disk-trailing">
            {b.group !== "ready" && (
              <span className="disk-bar" aria-hidden="true">
                <span className="disk-bar-fill" style={{ width: `${pct}%` }} />
              </span>
            )}
            <span className="disk-size">{formatBytes(b.doc.audio_bytes)}</span>
            {confirming ? (
              <span className="disk-confirm" role="group" aria-label={`Delete audio for ${b.doc.title}`}>
                <button type="button" className="dl-link disk-danger" onClick={() => void deleteAudio(b.doc.doc_id)}>
                  Delete
                </button>
                <button type="button" className="dl-link" onClick={() => setConfirmId(null)}>
                  Cancel
                </button>
              </span>
            ) : (
              <button
                type="button"
                className="dl-link disk-delete"
                aria-label={`Delete audio for ${b.doc.title}`}
                onClick={() => setConfirmId(b.doc.doc_id)}
              >
                Delete audio
              </button>
            )}
          </span>
        }
      />
    );
  }

  function section(title: string, list: DiskBook[], hint?: string) {
    if (list.length === 0) return null;
    return (
      <section className="dl-section" aria-label={title}>
        <SectionHeader title={title} count={list.length} />
        {hint && <p className="disk-hint">{hint}</p>}
        <ul className="dl-list">{list.map(row)}</ul>
      </section>
    );
  }

  return (
    <>
      {header(null)}
      <div className="library-panel disk-tab">
        {!data ? (
          <p className="settings-loading">{loadError ?? "Loading…"}</p>
        ) : (
          <>
            <div className="disk-summary" role="status">
              <span className="disk-summary-total">{formatBytes(data.total_bytes)}</span> of audio on this computer
              <span className="disk-summary-counts">
                {[
                  `${ready.length} ready`,
                  partial.length > 0 ? `${partial.length} partly prepared` : null,
                  listening.length > 0 ? `${listening.length} from listening` : null,
                  `${notPrepared} not prepared`,
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </span>
            </div>
            {loadError && (
              <div className="settings-error" role="alert">
                {loadError}
              </div>
            )}
            {books.length === 0 && <p className="disk-hint">No book has audio on this computer yet.</p>}
            {section("Ready", ready, "These play without waiting, also offline.")}
            {section("Partly prepared", partial)}
            {section(
              "Made while listening",
              listening,
              keep ? undefined : `Audio made while you listen is removed ${data.audio_retention_days} days after you last play the book.`,
            )}
          </>
        )}
      </div>
    </>
  );
}
