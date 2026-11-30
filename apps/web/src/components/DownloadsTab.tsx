import { useCallback, useEffect, useId, useRef, useState } from "react";
import type { KeyboardEvent as ReactKeyboardEvent } from "react";
import * as api from "../api/client";
import { globalEventsUrl, subscribeToEvents } from "../api/sse";
import type { GenerationItem, StorageAudio, StorageDoc } from "../api/types";
import { useReaderStore } from "../store/reader";
import { CoverThumb } from "./CoverThumb";
import { IconEllipsis } from "./icons";

/** While something is downloading, progress changes with no storage event, so
 * storage is re-read on this cadence; idle, a slow safety net is enough
 * (`storage.changed` covers deletions instantly). */
const ACTIVE_REFRESH_MS = 3_000;
const IDLE_REFRESH_MS = 30_000;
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
 * computer" when the global keep switch is on. Empty for downloaded audio,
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

/** "12 min left", "1 h 5 min left", "less than a minute left"; null = unknown. */
export function formatEta(seconds: number | null): string | null {
  if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return null;
  const mins = Math.round(seconds / 60);
  if (mins < 1) return "less than a minute left";
  if (mins < 60) return `${mins} min left`;
  const h = Math.floor(mins / 60);
  const m = mins % 60;
  return m === 0 ? `${h} h left` : `${h} h ${m} min left`;
}

function percent(item: GenerationItem): number {
  return Math.max(0, Math.min(100, Math.floor(item.fraction * 100)));
}

/** ⋯ menu for one row. Always-visible trigger; arrow keys move between items,
 * Escape closes and returns focus. `confirmLabel` adds an inline second step
 * (no modal) to the destructive item. */
interface MenuAction {
  label: string;
  onSelect: () => void;
  disabled?: boolean;
  /** Destructive: asks "<confirmText>?" with Remove / Cancel before running. */
  confirm?: { question: string; yes: string };
}

function RowMenu({ title, actions }: { title: string; actions: MenuAction[] }) {
  const [open, setOpen] = useState(false);
  const [confirming, setConfirming] = useState<MenuAction | null>(null);
  const wrap = useRef<HTMLSpanElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const menuId = useId();

  const close = useCallback((refocus: boolean) => {
    setOpen(false);
    setConfirming(null);
    if (refocus) trigger.current?.focus();
  }, []);

  useEffect(() => {
    if (!open) return;
    const items = wrap.current?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]:not(:disabled)');
    items?.[0]?.focus();
    const onDown = (e: MouseEvent) => {
      if (wrap.current && !wrap.current.contains(e.target as Node)) close(false);
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [open, confirming, close]);

  function onKeyDown(e: ReactKeyboardEvent): void {
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      close(true);
      return;
    }
    if (e.key === "Tab") {
      close(false);
      return;
    }
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp" && e.key !== "Home" && e.key !== "End") return;
    e.preventDefault();
    const items = [
      ...(wrap.current?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]:not(:disabled)') ?? []),
    ];
    if (items.length === 0) return;
    const at = items.indexOf(document.activeElement as HTMLButtonElement);
    let next = at;
    if (e.key === "ArrowDown") next = (at + 1) % items.length;
    else if (e.key === "ArrowUp") next = (at - 1 + items.length) % items.length;
    else if (e.key === "Home") next = 0;
    else next = items.length - 1;
    items[next].focus();
  }

  return (
    <span className="dl-menu-wrap" ref={wrap}>
      <button
        ref={trigger}
        type="button"
        className="dl-menu-button"
        aria-label={`More actions for ${title}`}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        onClick={() => (open ? close(false) : setOpen(true))}
      >
        <IconEllipsis />
      </button>
      {open && (
        <div id={menuId} className="dl-menu" role="menu" aria-label={`Actions for ${title}`} onKeyDown={onKeyDown}>
          {confirming ? (
            <>
              <div className="dl-menu-question" role="none">
                {confirming.confirm?.question}
              </div>
              <button
                type="button"
                role="menuitem"
                className="dl-menu-item dl-menu-danger"
                onClick={() => {
                  const run = confirming.onSelect;
                  close(true);
                  run();
                }}
              >
                {confirming.confirm?.yes}
              </button>
              <button type="button" role="menuitem" className="dl-menu-item" onClick={() => setConfirming(null)}>
                Cancel
              </button>
            </>
          ) : (
            actions.map((a) => (
              <button
                key={a.label}
                type="button"
                role="menuitem"
                className={`dl-menu-item${a.confirm ? " dl-menu-danger" : ""}`}
                disabled={a.disabled}
                onClick={() => {
                  if (a.confirm) {
                    setConfirming(a);
                    return;
                  }
                  close(true);
                  a.onSelect();
                }}
              >
                {a.label}
              </button>
            ))
          )}
        </div>
      )}
    </span>
  );
}

function Section({ title, count, children }: { title: string; count: number; children: React.ReactNode }) {
  const id = useId();
  return (
    <section className="dl-section" aria-labelledby={id}>
      <h2 className="dl-section-title" id={id}>
        {title} <span className="dl-count">{count}</span>
      </h2>
      <ul className="dl-list">{children}</ul>
    </section>
  );
}

function Row({
  docId,
  title,
  author,
  hasCover,
  current,
  onOpen,
  status,
  progress,
  error,
  trailing,
  menu,
}: {
  docId: string;
  title: string;
  author?: string | null;
  hasCover: boolean;
  current: boolean;
  onOpen: () => void;
  status: string;
  progress?: { pct: number; text: string };
  error?: string | null;
  trailing?: React.ReactNode;
  menu: React.ReactNode;
}) {
  return (
    <li className={`dl-row${current ? " active" : ""}`} data-doc-id={docId}>
      <div className="dl-cover">
        <CoverThumb docId={docId} src={api.docCoverUrl(docId)} hasCover={hasCover} />
      </div>
      <div className="dl-body">
        <button type="button" className="dl-title" title={title} onClick={onOpen}>
          {title}
        </button>
        {author && <div className="dl-author">{author}</div>}
        {progress && (
          <progress
            className="dl-progress"
            max={100}
            value={progress.pct}
            aria-label={`Download progress for ${title}`}
            aria-valuetext={progress.text}
          />
        )}
        <div className="dl-status">{status}</div>
        {error && (
          <div className="dl-error" role="alert">
            {error}
          </div>
        )}
      </div>
      {trailing}
      {menu}
    </li>
  );
}

/** The Downloads page: the one place for the download queue and for audio
 * kept on this computer. States: Waiting, Downloading, Paused, Downloaded. */
export function DownloadsTab({
  currentDocId,
  onSelect,
  onChooseBooks,
}: {
  currentDocId: string | null;
  onSelect: (docId: string) => void;
  /** Navigate to All books; the page then asks the library to start selecting. */
  onChooseBooks?: () => void;
}) {
  const engines = useReaderStore((s) => s.engines);
  const documents = useReaderStore((s) => s.documents);
  const generation = useReaderStore((s) => s.generation);
  const enqueueBatch = useReaderStore((s) => s.enqueueGenerationBatch);
  const dequeue = useReaderStore((s) => s.dequeueGeneration);
  const reorder = useReaderStore((s) => s.reorderGeneration);
  const setPaused = useReaderStore((s) => s.setDownloadsPaused);
  const refreshGeneration = useReaderStore((s) => s.refreshGeneration);
  const saveSettings = useReaderStore((s) => s.saveSettings);

  const [data, setData] = useState<StorageAudio | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [rowError, setRowError] = useState<{ id: string; message: string } | null>(null);
  const [announcement, setAnnouncement] = useState("");

  const lastFetch = useRef(0);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const mounted = useRef(true);

  const items = generation?.items ?? [];
  const downloading = items.some((i) => i.state === "generating");
  const busy = items.length > 0;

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
    void refreshGeneration?.();
    const sub = subscribeToEvents(globalEventsUrl(), {
      "storage.changed": scheduleRefresh,
      "generation.queue": scheduleRefresh,
    });
    return () => {
      mounted.current = false;
      sub.close();
      if (timer.current) clearTimeout(timer.current);
      timer.current = null;
    };
  }, [refresh, scheduleRefresh, refreshGeneration]);

  useEffect(() => {
    const interval = setInterval(scheduleRefresh, downloading ? ACTIVE_REFRESH_MS : IDLE_REFRESH_MS);
    return () => clearInterval(interval);
  }, [scheduleRefresh, downloading]);

  // Announce books that left the queue because they finished (not cancelled).
  const prevItems = useRef<Map<string, string>>(new Map());
  const cancelled = useRef<Set<string>>(new Set());
  useEffect(() => {
    if (!generation) return;
    const now = new Map(generation.items.map((i) => [i.doc_id, i.title]));
    for (const [id, title] of prevItems.current) {
      if (now.has(id)) continue;
      if (cancelled.current.delete(id)) continue;
      setAnnouncement(`Download finished: ${title}`);
      scheduleRefresh();
    }
    prevItems.current = now;
  }, [generation, scheduleRefresh]);

  function fail(docId: string, err: unknown): void {
    if (!mounted.current) return;
    const status = (err as { status?: number })?.status;
    setRowError({
      id: docId,
      message: status === 409 ? "Stop playback first" : err instanceof Error ? err.message : String(err),
    });
  }

  async function run(docId: string, fn: () => Promise<unknown>): Promise<void> {
    setRowError(null);
    try {
      await fn();
    } catch (err) {
      fail(docId, err);
    }
  }

  function move(index: number, delta: number): Promise<void> {
    const ids = items.map((i) => i.doc_id);
    const to = index + delta;
    if (to < 0 || to >= ids.length) return Promise.resolve();
    [ids[index], ids[to]] = [ids[to], ids[index]];
    return reorder(ids);
  }

  function chooseBooks(): void {
    onChooseBooks?.();
    // The library mounts after navigation; give it a beat to listen.
    setTimeout(() => window.dispatchEvent(new CustomEvent("kotoba:select-books")), 50);
  }

  /** Display name only; no raw voice ids ("af_heart") in the UI. */
  function voiceName(engineId: string | null, voiceId: string | null): string | null {
    if (!engineId || !voiceId) return null;
    return engines.find((e) => e.id === engineId)?.voices?.find((v) => v.id === voiceId)?.name ?? null;
  }
  const docInfo = (id: string) => documents.find((d) => d.id === id);

  const queuedIds = new Set(items.map((i) => i.doc_id));
  const pausedAll = generation?.downloads_paused ?? false;
  const gpuPaused = generation?.paused ?? false;

  // Failed books need a look; the rest are in the normal flow.
  const attention = items.filter((i) => i.failed > 0);
  const flow = items.filter((i) => i.failed === 0);
  const ordered = [...flow.filter((i) => i.state === "generating"), ...flow.filter((i) => i.state !== "generating")];

  const storageDocs = data?.docs ?? [];
  const downloaded = storageDocs.filter((d) => d.downloaded && !queuedIds.has(d.doc_id));
  const recent = storageDocs.filter((d) => !d.downloaded && !queuedIds.has(d.doc_id) && d.audio_bytes > 0);

  const waiting = items.filter((i) => i.state === "queued").length;
  const active = items.filter((i) => i.state === "generating").length;
  const summary: string[] = [];
  if (pausedAll && busy) summary.push("Paused");
  if (active > 0) summary.push(`${active} downloading`);
  if (waiting > 0) summary.push(`${waiting} waiting`);
  if (data) summary.push(`${formatBytes(data.total_bytes)} on this computer`);

  function queueRow(item: GenerationItem) {
    const index = items.findIndex((i) => i.doc_id === item.doc_id);
    const info = docInfo(item.doc_id);
    const pct = percent(item);
    const eta = formatEta(item.eta_s);
    const isActive = item.state === "generating";
    const stalled = !isActive && (pausedAll || gpuPaused);
    let status: string;
    if (item.failed > 0) {
      status = `${item.failed} ${item.failed === 1 ? "section" : "sections"} couldn't be made`;
    } else if (isActive) {
      status = eta ? `${pct}% · ${eta}` : `${pct}%`;
    } else if (stalled) {
      status = pct > 0 ? `Paused · ${pct}%` : "Paused";
    } else {
      status = `Waiting · #${index + 1}`;
    }
    const showBar = item.failed === 0 && (isActive || pct > 0);
    const actions: MenuAction[] = [];
    if (!isActive) {
      actions.push({
        label: "Download next",
        disabled: index === 0,
        onSelect: () => void run(item.doc_id, () => enqueueBatch([item.doc_id], 0)),
      });
      actions.push({
        label: "Move up",
        disabled: index === 0,
        onSelect: () => void run(item.doc_id, () => move(index, -1)),
      });
      actions.push({
        label: "Move down",
        disabled: index === items.length - 1,
        onSelect: () => void run(item.doc_id, () => move(index, 1)),
      });
    }
    actions.push({ label: "Open book", onSelect: () => onSelect(item.doc_id) });
    actions.push({
      label: "Cancel download",
      onSelect: () => {
        cancelled.current.add(item.doc_id);
        void run(item.doc_id, () => dequeue(item.doc_id));
      },
    });
    return (
      <Row
        key={item.doc_id}
        docId={item.doc_id}
        title={item.title}
        author={info?.author}
        hasCover={info?.has_cover ?? false}
        current={item.doc_id === currentDocId}
        onOpen={() => onSelect(item.doc_id)}
        status={status}
        progress={
          showBar
            ? {
                pct,
                text: `${pct} percent${eta ? `, ${eta}` : ""}`,
              }
            : undefined
        }
        error={rowError?.id === item.doc_id ? rowError.message : null}
        menu={<RowMenu title={item.title} actions={actions} />}
      />
    );
  }

  function removeAction(docId: string, label: string, question: string): MenuAction {
    return {
      label,
      confirm: { question, yes: "Remove" },
      onSelect: () =>
        void run(docId, async () => {
          await api.deleteDocAudio(docId);
          await refresh();
        }),
    };
  }

  function storageRow(doc: StorageDoc, kind: "downloaded" | "recent") {
    const info = docInfo(doc.doc_id);
    const best = [...doc.voices].sort((a, b) => b.bytes - a.bytes)[0];
    const voice = best ? voiceName(best.engine_id, best.voice_id) : null;
    const size = formatBytes(doc.audio_bytes);
    let status: string;
    if (kind === "downloaded") {
      status = ["Downloaded", size, voice].filter(Boolean).join(" · ");
    } else {
      const expiry = expiryLabel(doc, data?.keep_synthesized_audio ?? false);
      status = [expiry, size].filter(Boolean).join(" · ");
    }
    const actions: MenuAction[] = [
      { label: "Open book", onSelect: () => onSelect(doc.doc_id) },
      kind === "downloaded"
        ? removeAction(doc.doc_id, "Remove download", "Remove download?")
        : removeAction(doc.doc_id, "Remove audio", "Remove audio?"),
    ];
    return (
      <Row
        key={doc.doc_id}
        docId={doc.doc_id}
        title={doc.title}
        author={info?.author}
        hasCover={info?.has_cover ?? false}
        current={doc.doc_id === currentDocId}
        onOpen={() => onSelect(doc.doc_id)}
        status={status}
        error={rowError?.id === doc.doc_id ? rowError.message : null}
        trailing={
          kind === "recent" ? (
            <button
              type="button"
              className="dl-action"
              aria-label={`Download ${doc.title}`}
              onClick={() => void run(doc.doc_id, () => enqueueBatch([doc.doc_id], null))}
            >
              Download
            </button>
          ) : undefined
        }
        menu={<RowMenu title={doc.title} actions={actions} />}
      />
    );
  }

  const loaded = data != null;
  const nothing = loaded && items.length === 0 && downloaded.length === 0;

  return (
    <div className="library-panel dl-page">
      <div className="dl-toolbar">
        <p className="dl-summary">{summary.join(" · ")}</p>
        <div className="dl-toolbar-actions">
          {busy && (
            <button type="button" className="dl-ghost" onClick={() => void run("", () => setPaused(!pausedAll))}>
              {pausedAll ? "Resume" : "Pause all"}
            </button>
          )}
          <button type="button" className="dl-ghost" onClick={chooseBooks}>
            Choose books
          </button>
        </div>
      </div>

      <div className="visually-hidden" role="status" aria-live="polite">
        {announcement}
      </div>

      {busy && !pausedAll && gpuPaused && (
        <p className="dl-note">
          {generation?.vram_pressure
            ? "Waiting for another app to free up the graphics card."
            : "Audio making is paused in Settings."}
        </p>
      )}

      {busy && !gpuPaused && generation?.gpu_mode === "balanced" && (
        <p className="dl-note dl-note-action">
          <span>Downloads only run in Full GPU mode. Balanced mode makes audio just for what you&rsquo;re playing.</span>
          <button
            type="button"
            className="dl-ghost"
            onClick={() =>
              void run("", async () => {
                await saveSettings({ gpu_mode: "full" });
                await refreshGeneration?.();
              })
            }
          >
            Use Full mode
          </button>
        </p>
      )}

      {!loaded && !busy && <p className="library-tab-message">{loadError ?? "Loading…"}</p>}
      {loadError && loaded && (
        <p className="dl-error" role="alert">
          {loadError}
        </p>
      )}

      {attention.length > 0 && (
        <Section title="Needs attention" count={attention.length}>
          {attention.map(queueRow)}
        </Section>
      )}

      {ordered.length > 0 && (
        <Section title="Downloading" count={ordered.length}>
          {ordered.map(queueRow)}
        </Section>
      )}

      {downloaded.length > 0 && (
        <Section title="Downloaded" count={downloaded.length}>
          {downloaded.map((d) => storageRow(d, "downloaded"))}
        </Section>
      )}

      {nothing && (
        <div className="dl-empty">
          <h2 className="dl-empty-title">No downloads yet</h2>
          <p className="dl-empty-text">Download books to listen without waiting, or to send them to your phone.</p>
          <button type="button" className="dl-ghost" onClick={chooseBooks}>
            Choose books
          </button>
        </div>
      )}

      {recent.length > 0 && (
        <Section title="Played recently" count={recent.length}>
          {recent.map((d) => storageRow(d, "recent"))}
        </Section>
      )}
    </div>
  );
}
