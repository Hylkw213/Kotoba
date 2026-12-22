/** "Storage" (sidebar > Library): which books have audio on this
 * computer and how much of each, so it's clear what is ready to listen to
 * and what isn't. Laid out like a system storage page: the total, a bar
 * split by kind, then one table of books sorted by size (what takes the
 * space first), filtered by kind:
 *
 * - Ready: every part prepared with some voice.
 * - Partly prepared: prepared in part (in the queue, or stopped).
 * - From listening: a few parts from playing the book.
 *
 * Exported audiobooks (an .m4b or .mp3 made by Export) count in the total
 * too, so they get their own part of the bar and a short list under the
 * table, each with a delete: a book can have an export and no other audio.
 *
 * Each row names the voice (and voice model) the audio was made with, its
 * status and size, and can delete the audio (asks inline first). A
 * checkbox column selects books (the header one: every shown book) for
 * the selection bar: prepare them with another model/voice, or delete
 * their audio. Data: `GET /api/storage/audio`, refreshed
 * on `storage.changed` / `generation.queue` and every 30 s while books are
 * being prepared. Settings > Storage keeps its compact list. */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import * as api from "../api/client";
import { globalEventsUrl, subscribeToEvents } from "../api/sse";
import type { Document, Engine, StorageAudio, StorageDoc, StorageVoice } from "../api/types";
import { useReaderStore } from "../store/reader";
import { CoverThumb } from "./CoverThumb";
import { IconNavTrash } from "./icons";
import { PrepareDialog } from "./PrepareDialog";
import { formatBytes } from "../lib/format";
import { Button } from "../ui";

const REFRESH_MS = 30_000;
const THROTTLE_MS = 1_500;

export type DiskGroup = "ready" | "partial" | "listening";

export interface DiskBook {
  doc: StorageDoc;
  group: DiskGroup;
  /** The voice to describe the book by: the one it plays in, else a complete
   * one, else the one with the most parts. */
  main: StorageVoice | null;
  /** 0..1 of the parts the book plays (without a voice yet: of `main`'s). */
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
      const plays = doc.plays ?? [];
      const main =
        voices.find((v) => v.engine_id === plays[0]?.engine_id && v.voice_id === plays[0]?.voice_id) ??
        voices.find(complete) ??
        voices[0] ??
        null;
      let fraction = main && main.chunks_total > 0 ? Math.min(1, main.chunks_ready / main.chunks_total) : 0;
      // Audio in a voice it no longer plays doesn't make a book ready.
      if (doc.chunks_total && (plays.length > 0 || doc.unused_bytes))
        fraction = Math.min(1, plays.reduce((n, p) => n + p.parts, 0) / doc.chunks_total);
      const group: DiskGroup =
        fraction >= 1 ? "ready" : doc.downloaded || queuedIds.has(doc.doc_id) ? "partial" : "listening";
      return { doc, group, main, fraction };
    });
}

/** "Kokoro · Heart" from the engines list, falling back to the ids. */
export function voiceLabel(v: StorageVoice, engines: Engine[]): string {
  const engine = engines.find((e) => e.id === v.engine_id);
  const voice = engine?.voices.find((x) => x.id === v.voice_id);
  return `${engine?.display_name ?? v.engine_id} · ${voice?.name ?? v.voice_id}`;
}

/** "Nova 33%, Alloy 33%, Heart 33%": how much of the book plays in which
 * voice; null for a book in one voice. */
export function mixLabel(doc: StorageDoc, engines: Engine[]): string | null {
  const plays = doc.plays ?? [];
  const total = doc.chunks_total ?? 0;
  if (plays.length < 2 || total === 0) return null;
  return plays
    .map((p) => {
      const name = engines.find((e) => e.id === p.engine_id)?.voices.find((v) => v.id === p.voice_id)?.name;
      const pct = Math.floor((p.parts / total) * 100);
      return `${name ?? "Deleted voice"} ${pct < 1 ? "<1" : pct}%`;
    })
    .join(", ");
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
  const [unusedId, setUnusedId] = useState<string | null>(null);
  const [rowError, setRowError] = useState<{ id: string; message: string } | null>(null);
  const [filter, setFilter] = useState<DiskGroup | null>(null);
  // Rows deleted but not yet gone from the server's listing: hidden at
  // once, so a delete answers immediately (the listing can take a moment).
  const [removing, setRemoving] = useState<Set<string>>(() => new Set());
  const [selected, setSelected] = useState<Set<string>>(() => new Set());
  const [bulk, setBulk] = useState<"confirm-delete" | "prepare" | null>(null);
  const [bulkError, setBulkError] = useState<string | null>(null);
  const [confirmExport, setConfirmExport] = useState<string | null>(null);
  const [removingExports, setRemovingExports] = useState<Set<string>>(() => new Set());
  const [exportError, setExportError] = useState<{ id: string; message: string } | null>(null);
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
  const books = useMemo(
    () => (data ? classify(data.docs.filter((d) => !removing.has(d.doc_id)), queuedIds) : []),
    [data, queuedIds, removing],
  );

  /** Deletes several books' audio (rows hidden at once), then says how
   * many failed, if any. */
  async function deleteSelected(ids: string[]): Promise<void> {
    setBulk(null);
    setBulkError(null);
    setRemoving((prev) => new Set([...prev, ...ids]));
    const failed: string[] = [];
    let playing = false;
    for (const id of ids) {
      try {
        await api.deleteDocAudio(id);
      } catch (err) {
        failed.push(id);
        if ((err as { status?: number })?.status === 409) playing = true;
      }
    }
    try {
      await refresh();
    } finally {
      if (mounted.current) {
        setRemoving((prev) => new Set([...prev].filter((id) => !ids.includes(id))));
        setSelected(new Set(failed));
        if (failed.length > 0)
          setBulkError(
            `${failed.length === 1 ? "1 book" : `${failed.length} books`} kept ${failed.length === 1 ? "its" : "their"} audio${playing ? ": stop playback first" : ""}.`,
          );
      }
    }
  }

  async function deleteExportFile(jobId: string): Promise<void> {
    setExportError(null);
    setConfirmExport(null);
    setRemovingExports((prev) => new Set(prev).add(jobId));
    try {
      await api.deleteExport(jobId);
      await refresh();
    } catch (err) {
      if (mounted.current) setExportError({ id: jobId, message: err instanceof Error ? err.message : String(err) });
    } finally {
      if (mounted.current)
        setRemovingExports((prev) => {
          const next = new Set(prev);
          next.delete(jobId);
          return next;
        });
    }
  }

  async function deleteUnused(docId: string): Promise<void> {
    setRowError(null);
    setUnusedId(null);
    try {
      await api.deleteUnusedAudio(docId);
      await refresh();
    } catch (err) {
      if (!mounted.current) return;
      const status = (err as { status?: number })?.status;
      setRowError({
        id: docId,
        message:
          status === 409
            ? "Still in use by an export or a voice change: try again when that's done"
            : err instanceof Error ? err.message : String(err),
      });
    }
  }

  async function deleteAudio(docId: string): Promise<void> {
    setRowError(null);
    setConfirmId(null);
    const unhide = () =>
      setRemoving((prev) => {
        const next = new Set(prev);
        next.delete(docId);
        return next;
      });
    setRemoving((prev) => new Set(prev).add(docId));
    try {
      await api.deleteDocAudio(docId);
      await refresh();
      if (mounted.current) unhide();
    } catch (err) {
      if (!mounted.current) return;
      unhide();
      const status = (err as { status?: number })?.status;
      setRowError({
        id: docId,
        message: status === 409 ? "Stop playback first" : err instanceof Error ? err.message : String(err),
      });
    }
  }

  const groups: { id: DiskGroup; label: string; tone: string }[] = [
    { id: "ready", label: "Ready", tone: "ready" },
    { id: "partial", label: "Partly prepared", tone: "partial" },
    { id: "listening", label: "From listening", tone: "listening" },
  ];
  const totals = groups.map((g) => {
    const list = books.filter((b) => b.group === g.id);
    return { ...g, count: list.length, bytes: list.reduce((n, b) => n + b.doc.audio_bytes, 0) };
  });
  const exported = (data?.docs ?? [])
    .flatMap((doc) => doc.exports.map((exp) => ({ doc, exp })))
    .filter((x) => x.exp.bytes > 0 && !removingExports.has(x.exp.job_id))
    .sort((a, b) => b.exp.bytes - a.exp.bytes || a.doc.title.localeCompare(b.doc.title));
  const exportedBytes = exported.reduce((n, x) => n + x.exp.bytes, 0);
  const segments = [
    ...totals,
    { id: "exports", label: "Exported audiobooks", tone: "exports", count: exported.length, bytes: exportedBytes },
  ];
  const barTotal = segments.reduce((n, t) => n + t.bytes, 0);
  const withAudio = new Set(books.map((b) => b.doc.doc_id));
  const notPrepared = documents.filter((d) => !d.deleted_at && !withAudio.has(d.id)).length;
  // A filter whose group emptied (its last book deleted) falls back to All.
  const active = filter && totals.some((t) => t.id === filter && t.count > 0) ? filter : null;
  const shown = books
    .filter((b) => !active || b.group === active)
    .sort((a, b) => b.doc.audio_bytes - a.doc.audio_bytes || a.doc.title.localeCompare(b.doc.title));
  const hint =
    active === "ready"
      ? "These play without waiting, also offline."
      : active === "listening"
        ? "Audio made while you listen. It stays until you delete it."
        : null;

  function status(b: DiskBook) {
    const pct = Math.floor(b.fraction * 100);
    if (b.group === "ready")
      return (
        <span className="disk-status">
          <ProgressRing fraction={1} />
          Ready
        </span>
      );
    const text =
      b.group === "partial"
        ? `${pct}%${queuedIds.has(b.doc.doc_id) ? " · queued" : ""}`
        : `${pct}%`;
    return (
      <span className="disk-status" title={`${pct}% of the book prepared`}>
        <ProgressRing fraction={b.fraction} />
        {text}
      </span>
    );
  }

  const shownIds = shown.map((b) => b.doc.doc_id);
  const shownSelected = shownIds.filter((id) => selected.has(id)).length;
  // Selected books that still have audio (a delete or refresh can drop some).
  const picked = books.filter((b) => selected.has(b.doc.doc_id));
  const pickedBytes = picked.reduce((n, b) => n + b.doc.audio_bytes, 0);
  const pickedDocs = picked.map((b) => byId.get(b.doc.doc_id)).filter((d): d is Document => !!d);
  function toggle(id: string) {
    setBulkError(null);
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }
  function toggleAllShown() {
    setBulkError(null);
    setSelected((prev) => {
      const next = new Set(prev);
      if (shownSelected === shownIds.length) shownIds.forEach((id) => next.delete(id));
      else shownIds.forEach((id) => next.add(id));
      return next;
    });
  }

  function row(b: DiskBook) {
    const doc = byId.get(b.doc.doc_id);
    const others = b.doc.voices.length - 1;
    const voice =
      mixLabel(b.doc, engines) ?? (b.main ? voiceLabel(b.main, engines) + (others > 0 ? ` +${others}` : "") : "");
    const unused = b.doc.unused_bytes ?? 0;
    const confirmingUnused = unusedId === b.doc.doc_id;
    const confirming = confirmId === b.doc.doc_id || confirmingUnused;
    const error = rowError?.id === b.doc.doc_id ? rowError.message : null;
    return (
      <li
        key={b.doc.doc_id}
        className={`disk-row${b.doc.doc_id === currentDocId ? " active" : ""}${confirming ? " confirming" : ""}${selected.has(b.doc.doc_id) ? " selected" : ""}`}
        data-doc-id={b.doc.doc_id}
        data-group={b.group}
      >
        <span className="disk-check-cell">
          <input
            type="checkbox"
            className="disk-check"
            aria-label={`Select ${b.doc.title}`}
            checked={selected.has(b.doc.doc_id)}
            onChange={() => toggle(b.doc.doc_id)}
          />
        </span>
        <span className="disk-cover" aria-hidden="true">
          <CoverThumb docId={b.doc.doc_id} src={api.docCoverUrl(b.doc.doc_id)} hasCover={doc?.has_cover ?? false} />
        </span>
        <span className="disk-book">
          <button type="button" className="disk-title" title={b.doc.title} onClick={() => onSelect(b.doc.doc_id)}>
            {b.doc.title}
          </button>
          {error ? (
            <span className="disk-error" role="alert">
              {error}
            </span>
          ) : (
            doc?.author && <span className="disk-author">{doc.author}</span>
          )}
          {unused > 0 && (
            <button
              type="button"
              className="disk-unused"
              aria-label={`Delete unused audio for ${b.doc.title}`}
              title="Audio in other voices, which this book doesn't play now"
              onClick={() => {
                setConfirmId(null);
                setUnusedId(b.doc.doc_id);
              }}
            >
              Delete unused · {formatBytes(unused)}
            </button>
          )}
        </span>
        <span className={`disk-voice${(b.doc.plays?.length ?? 0) > 1 ? " mixed" : ""}`} title={voice}>
          {voice}
        </span>
        {status(b)}
        <span className="disk-size">{formatBytes(b.doc.audio_bytes)}</span>
        <span className="disk-action">
          <button
            type="button"
            className="disk-delete"
            aria-label={`Delete audio for ${b.doc.title}`}
            title="Delete audio"
            onClick={() => {
              setUnusedId(null);
              setConfirmId(b.doc.doc_id);
            }}
          >
            <IconNavTrash />
          </button>
        </span>
        {confirming && (
          <span
            className="disk-confirm"
            role="group"
            aria-label={`Delete ${confirmingUnused ? "unused " : ""}audio for ${b.doc.title}`}
          >
            {confirmingUnused
              ? `Delete ${formatBytes(unused)} in voices this book doesn't play now?`
              : `Delete ${formatBytes(b.doc.audio_bytes)} of audio?`}
            <Button
              variant="danger"
              size="sm"
              pill
              className="disk-confirm-delete"
              onClick={() => void (confirmingUnused ? deleteUnused : deleteAudio)(b.doc.doc_id)}
            >
              Delete
            </Button>
            <Button
              size="sm"
              pill
              className="disk-confirm-cancel"
              onClick={() => {
                setConfirmId(null);
                setUnusedId(null);
              }}
            >
              Cancel
            </Button>
          </span>
        )}
      </li>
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
            <section className="disk-usage" aria-label="Audio on this computer">
              <p className="disk-usage-total">
                <span className="disk-usage-bytes">
                  {formatBytes(
                    data.total_bytes -
                      data.docs.filter((d) => removing.has(d.doc_id)).reduce((n, d) => n + d.audio_bytes, 0) -
                      data.docs
                        .flatMap((d) => d.exports)
                        .filter((e) => removingExports.has(e.job_id))
                        .reduce((n, e) => n + e.bytes, 0),
                  )}
                </span> of audio on this computer
              </p>
              {barTotal > 0 && (
                <div className="disk-usage-bar" aria-hidden="true">
                  {segments
                    .filter((t) => t.bytes > 0)
                    .map((t) => (
                      <span key={t.id} className={`disk-seg ${t.tone}`} style={{ flexGrow: t.bytes }} />
                    ))}
                </div>
              )}
              <ul className="disk-legend">
                {segments
                  .filter((t) => t.count > 0)
                  .map((t) => (
                    <li key={t.id}>
                      <span className={`disk-swatch ${t.tone}`} aria-hidden="true" />
                      {t.label} <span className="disk-legend-value">{formatBytes(t.bytes)}</span>
                    </li>
                  ))}
                <li className="disk-legend-none">
                  {notPrepared} {notPrepared === 1 ? "book" : "books"} not prepared
                </li>
              </ul>
            </section>
            {loadError && (
              <div className="settings-error" role="alert">
                {loadError}
              </div>
            )}
            {books.length === 0 ? (
              <p className="disk-hint">
                {exported.length > 0
                  ? "No book has audio to play on this computer: the space above is exported audiobooks."
                  : "No book has audio on this computer yet."}
              </p>
            ) : (
              <>
                <div className="collection-chips disk-filter" role="group" aria-label="Show">
                  {[{ id: null, label: "All", count: books.length }, ...totals.filter((t) => t.count > 0)].map((t) => (
                    <button
                      key={t.id ?? "all"}
                      type="button"
                      className={`collection-chip${active === t.id ? " active" : ""}`}
                      aria-pressed={active === t.id}
                      onClick={() => setFilter(t.id)}
                    >
                      {t.label}
                      <span className="collection-chip-count">{t.count}</span>
                    </button>
                  ))}
                </div>
                {hint && <p className="disk-hint">{hint}</p>}
                <div className="disk-table">
                  <div className="disk-head">
                    <span className="disk-check-cell">
                      <input
                        type="checkbox"
                        className="disk-check"
                        aria-label={shownSelected === shownIds.length ? "Select none" : "Select all"}
                        checked={shownIds.length > 0 && shownSelected === shownIds.length}
                        ref={(el) => {
                          if (el) el.indeterminate = shownSelected > 0 && shownSelected < shownIds.length;
                        }}
                        onChange={toggleAllShown}
                      />
                    </span>
                    <span className="disk-head-book" aria-hidden="true">Book</span>
                    <span aria-hidden="true">Voice</span>
                    <span aria-hidden="true">Status</span>
                    <span className="disk-head-size" aria-hidden="true">Size</span>
                  </div>
                  <ul className="disk-list" aria-label={active ? totals.find((t) => t.id === active)!.label : "All"}>
                    {shown.map(row)}
                  </ul>
                </div>
                {picked.length > 0 &&
                  (bulk === "confirm-delete" ? (
                    <div className="disk-selbar" role="group" aria-label="Confirm deleting">
                      <span className="disk-selbar-text">
                        Delete {formatBytes(pickedBytes)} of audio from{" "}
                        {picked.length === 1 ? "1 book" : `${picked.length} books`}? The books stay in the library.
                      </span>
                      <span className="disk-selbar-actions">
                        <Button
                          variant="destructive"
                          size="lg"
                          pill
                          className="selection-primary disk-selbar-danger"
                          onClick={() => void deleteSelected(picked.map((b) => b.doc.doc_id))}
                        >
                          Delete
                        </Button>
                        <Button size="lg" pill className="selection-secondary" onClick={() => setBulk(null)}>
                          Cancel
                        </Button>
                      </span>
                    </div>
                  ) : (
                    <div className="disk-selbar" role="toolbar" aria-label="Selection actions">
                      <span className="disk-selbar-text">
                        <strong>{picked.length} selected</strong>
                        <span className="disk-selbar-note"> · {formatBytes(pickedBytes)}</span>
                        {bulkError && <span className="disk-selbar-error"> · {bulkError}</span>}
                      </span>
                      <span className="disk-selbar-actions">
                        <Button
                          variant="primary"
                          size="lg"
                          pill
                          className="selection-primary"
                          disabled={pickedDocs.length === 0}
                          onClick={() => setBulk("prepare")}
                        >
                          Prepare…
                        </Button>
                        <Button size="lg" pill className="selection-secondary" onClick={() => setBulk("confirm-delete")}>
                          Delete audio
                        </Button>
                        <Button
                          size="lg"
                          pill
                          className="selection-secondary"
                          onClick={() => {
                            setSelected(new Set());
                            setBulkError(null);
                          }}
                        >
                          Clear
                        </Button>
                      </span>
                    </div>
                  ))}
                {bulk === "prepare" && pickedDocs.length > 0 && (
                  <PrepareDialog
                    docs={pickedDocs}
                    fractions={Object.fromEntries(picked.map((b) => [b.doc.doc_id, b.fraction]))}
                    onClose={() => setBulk(null)}
                    onPrepared={() => {
                      setSelected(new Set());
                      scheduleRefresh();
                    }}
                  />
                )}
              </>
            )}
            {exported.length > 0 && (
              <section className="disk-exports" aria-label="Exported audiobooks">
                <h3 className="disk-exports-title">Exported audiobooks</h3>
                <ul className="disk-exports-list">
                  {exported.map(({ doc, exp }) => {
                    const error = exportError?.id === exp.job_id ? exportError.message : null;
                    return (
                      <li key={exp.job_id} className="disk-export" data-job-id={exp.job_id}>
                        <button type="button" className="disk-title" title={doc.title} onClick={() => onSelect(doc.doc_id)}>
                          {doc.title}
                        </button>
                        <span className="disk-export-format">{exp.format.toUpperCase()}</span>
                        <span className="disk-size">{formatBytes(exp.bytes)}</span>
                        {confirmExport === exp.job_id ? (
                          <span className="disk-export-confirm" role="group" aria-label={`Delete the export of ${doc.title}`}>
                            <Button
                              variant="danger"
                              size="sm"
                              pill
                              className="disk-confirm-delete"
                              onClick={() => void deleteExportFile(exp.job_id)}
                            >
                              Delete
                            </Button>
                            <Button size="sm" pill className="disk-confirm-cancel" onClick={() => setConfirmExport(null)}>
                              Cancel
                            </Button>
                          </span>
                        ) : (
                          <button
                            type="button"
                            className="disk-delete"
                            aria-label={`Delete the export of ${doc.title}`}
                            title="Delete this exported file"
                            onClick={() => setConfirmExport(exp.job_id)}
                          >
                            <IconNavTrash />
                          </button>
                        )}
                        {error && (
                          <span className="disk-error" role="alert">
                            {error}
                          </span>
                        )}
                      </li>
                    );
                  })}
                </ul>
              </section>
            )}
          </>
        )}
      </div>
    </>
  );
}

/** How much of a book is prepared, at a glance: a ring that fills up, and a
 * solid disc with a check once every part is there. */
function ProgressRing({ fraction }: { fraction: number }) {
  const r = 6.25;
  const c = 2 * Math.PI * r;
  const done = fraction >= 1;
  return (
    <svg className={`disk-ring${done ? " done" : ""}`} viewBox="0 0 16 16" aria-hidden="true">
      {done ? (
        <>
          <circle cx="8" cy="8" r="8" className="disk-ring-disc" />
          <path d="M4.75 8.25l2.25 2.25 4.25-4.75" className="disk-ring-check" />
        </>
      ) : (
        <>
          <circle cx="8" cy="8" r={r} className="disk-ring-track" />
          <circle
            cx="8"
            cy="8"
            r={r}
            className="disk-ring-fill"
            strokeDasharray={`${Math.max(0.02, fraction) * c} ${c}`}
            transform="rotate(-90 8 8)"
          />
        </>
      )}
    </svg>
  );
}
