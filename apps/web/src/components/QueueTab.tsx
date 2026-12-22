import { useCallback, useEffect, useId, useRef, useState, useSyncExternalStore } from "react";
import type { KeyboardEvent as ReactKeyboardEvent, ReactNode } from "react";
import * as api from "../api/client";
import type { GenerationItem } from "../api/types";
import { loadQueueSpeedStat, subscribeQueueSpeedStat } from "../lib/queueSpeedStat";
import { useEnginePool } from "../lib/useEnginePool";
import { useReaderStore } from "../store/reader";
import { CoverThumb } from "./CoverThumb";
import { useSettingsSaver } from "../lib/useSettingsSaver";
import { busyName, engines } from "./enginePool";
import { EnginesButton } from "./EnginesButton";
import { FailedPartsDialog } from "./FailedPartsDialog";
import { IconEllipsis, IconNavSettings, IconPause, IconPlay } from "./icons";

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

const WORDS_PER_MINUTE = 150;
const CLEARED_KEY = "kotoba.queue.completedClearedBefore";
const COMPLETED_LIMIT = 20;
const DURATIONS_REFRESH_MS = 10_000;

/** "1 h 43 min", "12 min", "under a minute"; null = unknown. */
export function formatSpan(seconds: number | null): string | null {
  if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return null;
  const mins = Math.round(seconds / 60);
  if (mins < 1) return "under a minute";
  if (mins < 60) return `${mins} min`;
  const h = Math.floor(mins / 60);
  const m = mins % 60;
  return m === 0 ? `${h} h` : `${h} h ${m} min`;
}

/** "Prepared today 12:13", "Prepared yesterday 18:02", "Prepared 28 Nov". */
export function formatPrepared(iso: string, now: Date = new Date()): string {
  const t = new Date(iso);
  if (Number.isNaN(t.getTime())) return "Prepared";
  const day = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const diffDays = Math.round((day(now) - day(t)) / 86_400_000);
  const time = t.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
  if (diffDays === 0) return `Prepared today ${time}`;
  if (diffDays === 1) return `Prepared yesterday ${time}`;
  const date = t.toLocaleDateString([], {
    day: "numeric",
    month: "short",
    ...(t.getFullYear() !== now.getFullYear() ? { year: "numeric" } : {}),
  });
  return `Prepared ${date}`;
}

function readCleared(): number {
  try {
    const v = Number(window.localStorage.getItem(CLEARED_KEY));
    return Number.isFinite(v) ? v : 0;
  } catch {
    return 0;
  }
}

function writeCleared(ms: number): void {
  try {
    window.localStorage.setItem(CLEARED_KEY, String(ms));
  } catch {
    // Private mode etc.: the list just comes back next visit.
  }
}

function partsText(n: number): string {
  return `${n} ${n === 1 ? "part" : "parts"} couldn't be prepared`;
}

/** Steam-style section header: title, quiet count, hairline to the right,
 * optional action at the end. */
export function SectionHeader({ title, count, action }: { title: string; count: number; action?: React.ReactNode }) {
  return (
    <div className="dl-section-head">
      <h2 className="dl-section-title">
        {title} <span className="dl-count">{count}</span>
      </h2>
      <span className="dl-rule" aria-hidden="true" />
      {action}
    </div>
  );
}

interface Made {
  /** Audio seconds prepared so far, and the whole book's estimate. */
  madeS: number;
  totalS: number | null;
  avgChunkS: number;
}

/** Real durations of the parts prepared so far (cheap to refetch, throttled);
 * the total is extrapolated from the average part. */
function useMade(item: GenerationItem | null): Made | null {
  const [made, setMade] = useState<{ id: string; value: Made } | null>(null);
  const last = useRef(0);
  const id = item?.doc_id ?? null;
  const engine = item?.engine_id ?? null;
  const voice = item?.voice_id ?? null;
  const ready = item?.ready ?? 0;
  const total = item?.total ?? 0;

  useEffect(() => {
    if (!id || !engine || !voice || ready === 0) return;
    const wait = made?.id === id ? DURATIONS_REFRESH_MS - (Date.now() - last.current) : 0;
    let cancelled = false;
    const timer = setTimeout(
      () => {
        last.current = Date.now();
        void (async () => {
          try {
            const res = await api.getChunkDurations(id, engine, voice);
            if (cancelled) return;
            const known = res.durations.filter((d): d is number => typeof d === "number");
            if (known.length === 0) return;
            const madeS = known.reduce((a, b) => a + b, 0);
            const avg = madeS / known.length;
            setMade({ id, value: { madeS, avgChunkS: avg, totalS: total > 0 ? avg * total : null } });
          } catch {
            // Totals are a nicety; the part counts still show.
          }
        })();
      },
      Math.max(0, wait),
    );
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
    // `made` is read only for the throttle; re-running on it would loop.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id, engine, voice, ready, total]);

  return made && made.id === id ? made.value : null;
}

/** Speed as how much audio gets prepared each minute, scaled like a download rate (s, min, h). */
export function formatAudioPerMinute(realtimeFactor: number): string {
  const s = realtimeFactor * 60;
  if (s < 60) return `${Math.round(s)} s`;
  if (s < 3600) return `${(s / 60).toFixed(s < 600 ? 1 : 0)} min`;
  return `${(s / 3600).toFixed(1)} h`;
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className="dl-stat">
      <div className="dl-stat-label">{label}</div>
      <div className="dl-stat-value">{value}</div>
    </div>
  );
}

export function Row({
  docId,
  title,
  meta,
  hasCover,
  current,
  onOpen,
  error,
  failedText,
  onRetry,
  onDetails,
  trailing,
  menu,
}: {
  docId: string;
  title: string;
  meta: string;
  hasCover: boolean;
  current: boolean;
  onOpen: () => void;
  error?: string | null;
  failedText?: string | null;
  onRetry?: () => void;
  /** Inline "Details" link after `failedText` (the Couldn't finish rows). */
  onDetails?: () => void;
  trailing?: React.ReactNode;
  menu?: React.ReactNode;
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
        {meta && <div className="dl-meta">{meta}</div>}
        {failedText && (
          <div className="dl-failed">
            {failedText}
            {onRetry && (
              <button type="button" className="dl-link" onClick={onRetry}>
                Retry
              </button>
            )}
            {onDetails && (
              <button type="button" className="dl-link" onClick={onDetails}>
                Details
              </button>
            )}
          </div>
        )}
        {error && (
          <div className="dl-error" role="alert">
            {error}
          </div>
        )}
      </div>
      {trailing}
      {/* Rows without a menu keep its column, so every row's trailing
       * content ends on the same right edge. */}
      {menu ?? <span className="dl-menu-spacer" aria-hidden="true" />}
    </li>
  );
}

/** The Queue page, laid out like Steam's Downloads: a banner for the book
 * being prepared, Up next, and Completed. Finished audio itself lives in the
 * Library (Prepared) and in Settings → Storage. */
export function QueueTab({
  currentDocId,
  onSelect,
  onChooseBooks,
  onOpenQueueSettings,
  header,
}: {
  currentDocId: string | null;
  onSelect: (docId: string) => void;
  /** Navigate to All books; the page then asks the library to start selecting. */
  onChooseBooks?: () => void;
  /** Open Settings on Performance, at the queue-related groups. */
  onOpenQueueSettings?: () => void;
  /** Wraps the page tools (Choose books, the cog) in the app's page header,
   * so they sit on the title row. Without it they get a toolbar row. */
  header?: (tools: ReactNode) => ReactNode;
}) {
  const documents = useReaderStore((s) => s.documents);
  const generation = useReaderStore((s) => s.generation);
  const enqueueBatch = useReaderStore((s) => s.enqueueGenerationBatch);
  const dequeue = useReaderStore((s) => s.dequeueGeneration);
  const reorder = useReaderStore((s) => s.reorderGeneration);
  const retry = useReaderStore((s) => s.retryGeneration);
  const setPaused = useReaderStore((s) => s.setDownloadsPaused);
  const refreshGeneration = useReaderStore((s) => s.refreshGeneration);
  const loadLibrary = useReaderStore((s) => s.loadLibrary);
  const speedStat = useSyncExternalStore(subscribeQueueSpeedStat, loadQueueSpeedStat);

  const [rowError, setRowError] = useState<{ id: string; message: string } | null>(null);
  const [announcement, setAnnouncement] = useState("");
  const [clearedBefore, setClearedBefore] = useState(readCleared);
  const mounted = useRef(true);

  const allItems = generation?.items ?? [];
  // A book whose remaining parts all failed ("failed") sits in its own
  // section: it never holds the banner, the lists or the sidebar count.
  const items = allItems.filter((i) => i.state !== "failed");
  const failedItems = allItems.filter((i) => i.state === "failed");
  const [detailsFor, setDetailsFor] = useState<string | null>(null);
  const busy = items.length > 0;
  const pausedAll = generation?.downloads_paused ?? false;
  const gpuPaused = generation?.paused ?? false;
  // The disk is full (#243), or the data folder can't be written (#244):
  // nothing new can be saved until that changes.
  const diskFull = generation?.disk_full ?? null;

  useEffect(() => {
    mounted.current = true;
    void refreshGeneration?.();
    return () => {
      mounted.current = false;
    };
  }, [refreshGeneration]);

  // The SSE event covers queue changes; the moving numbers need a poll.
  const polling = busy && !pausedAll && !gpuPaused;
  useEffect(() => {
    if (!polling) return;
    const t = setInterval(() => void refreshGeneration?.(), 3000);
    return () => clearInterval(t);
  }, [polling, refreshGeneration]);

  // Announce books that left the queue because they finished (not removed),
  // and reload the library so their "prepared at" time shows up.
  const prevItems = useRef<Map<string, string>>(new Map());
  const removed = useRef<Set<string>>(new Set());
  useEffect(() => {
    if (!generation) return;
    const now = new Map(generation.items.map((i) => [i.doc_id, i.title]));
    for (const [id, title] of prevItems.current) {
      if (now.has(id)) continue;
      if (removed.current.delete(id)) continue;
      setAnnouncement(`Finished preparing: ${title}`);
      void loadLibrary?.();
    }
    prevItems.current = now;
  }, [generation, loadLibrary]);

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

  const docInfo = (id: string) => documents.find((d) => d.id === id);

  // The banner shows the book being prepared; when none is, the first one up
  // next (held by a pause). With several books being
  // prepared at once (one per engine) no one book is special: the banner
  // sums them all up and holds every one of them as a row.
  const preparing = items.filter((i) => i.state === "generating");
  const atOnce = preparing.length;
  // How many engines the automatic pool is running right now (it grows and
  // shrinks with free video memory; every one works on the book being
  // prepared). Shown only while something is being prepared.
  const pool = useEnginePool();
  const saver = useSettingsSaver();
  const engineCount = atOnce > 0 && pool && pool.running > 0 ? pool.running : null;
  const group = atOnce > 1;
  const hero = preparing[0] ?? items[0] ?? null;
  const upNext = items.filter((i) => i !== hero && i.state !== "generating");
  const heroActive = hero?.state === "generating";
  const made = useMade(hero);

  const inQueue = new Set(allItems.map((i) => i.doc_id));
  const completed = documents
    .filter((d) => d.prepared_at && !inQueue.has(d.id))
    .map((d) => ({ doc: d, at: Date.parse(d.prepared_at as string) }))
    .filter((x) => Number.isFinite(x.at) && x.at > clearedBefore)
    .sort((a, b) => b.at - a.at)
    .slice(0, COMPLETED_LIMIT);

  function clearCompleted(): void {
    const now = Date.now();
    writeCleared(now);
    setClearedBefore(now);
  }

  function lengthText(id: string): string | null {
    const words = docInfo(id)?.total_words;
    if (!words || words <= 0) return null;
    const s = formatSpan((words / WORDS_PER_MINUTE) * 60);
    return s ? `about ${s}` : null;
  }

  function menuFor(item: GenerationItem, index: number) {
    const isActive = item.state === "generating";
    const actions: MenuAction[] = [];
    if (!isActive) {
      actions.push({
        label: "Prepare next",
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
      label: "Remove from queue",
      onSelect: () => {
        removed.current.add(item.doc_id);
        void run(item.doc_id, () => dequeue(item.doc_id));
      },
    });
    return <RowMenu title={item.title} actions={actions} />;
  }

  function upNextRow(item: GenerationItem) {
    const index = items.indexOf(item);
    const info = docInfo(item.doc_id);
    const pct = percent(item);
    const second = pct > 0 ? `${pct}% prepared` : lengthText(item.doc_id);
    const meta = [info?.author, second].filter(Boolean).join(" · ");
    return (
      <Row
        key={item.doc_id}
        docId={item.doc_id}
        title={item.title}
        meta={meta}
        hasCover={info?.has_cover ?? false}
        current={item.doc_id === currentDocId}
        onOpen={() => onSelect(item.doc_id)}
        failedText={item.failed > 0 ? partsText(item.failed) : null}
        onRetry={() => void run(item.doc_id, () => retry(item.doc_id))}
        error={rowError?.id === item.doc_id ? rowError.message : null}
        trailing={<span className="dl-position">#{index + 1}</span>}
        menu={menuFor(item, index)}
      />
    );
  }

  function failedRow(item: GenerationItem) {
    const info = docInfo(item.doc_id);
    const status = [partsText(item.failed), `${percent(item)}% prepared`].join(" · ");
    return (
      <Row
        key={item.doc_id}
        docId={item.doc_id}
        title={item.title}
        meta={info?.author ?? ""}
        hasCover={info?.has_cover ?? false}
        current={item.doc_id === currentDocId}
        onOpen={() => onSelect(item.doc_id)}
        failedText={status}
        onDetails={() => setDetailsFor(item.doc_id)}
        error={rowError?.id === item.doc_id ? rowError.message : null}
        trailing={
          <div className="dl-row-actions">
            <button type="button" className="dl-ghost" onClick={() => onSelect(item.doc_id)}>
              Listen anyway
            </button>
            <button type="button" className="dl-ghost" onClick={() => void run(item.doc_id, () => retry(item.doc_id))}>
              Retry
            </button>
          </div>
        }
        menu={
          <RowMenu
            title={item.title}
            actions={[
              {
                label: "Remove from queue",
                onSelect: () => {
                  removed.current.add(item.doc_id);
                  void run(item.doc_id, () => dequeue(item.doc_id));
                },
              },
            ]}
          />
        }
      />
    );
  }

  function preparingRow(item: GenerationItem) {
    const info = docInfo(item.doc_id);
    const pct = percent(item);
    const eta = formatEta(item.eta_s);
    return (
      <Row
        key={item.doc_id}
        docId={item.doc_id}
        title={item.title}
        meta={[info?.author, eta].filter(Boolean).join(" · ")}
        hasCover={info?.has_cover ?? false}
        current={item.doc_id === currentDocId}
        onOpen={() => onSelect(item.doc_id)}
        failedText={item.failed > 0 ? partsText(item.failed) : null}
        onRetry={() => void run(item.doc_id, () => retry(item.doc_id))}
        error={rowError?.id === item.doc_id ? rowError.message : null}
        trailing={
          // Time left reads in the meta line (like Up next's "% prepared");
          // the trailing column holds the bar and its percent on one line,
          // ending on the same edge as Up next's "#n".
          <div className="dl-preparing-progress">
            <progress
              className="dl-progress"
              max={100}
              value={pct}
              aria-label={`Preparing progress for ${item.title}`}
              aria-valuetext={`${pct} percent${eta ? `, ${eta}` : ""}`}
            />
            <span className="dl-preparing-pct">{pct}%</span>
          </div>
        }
        menu={menuFor(item, items.indexOf(item))}
      />
    );
  }

  /** "Preparing" or why the queue is held, plus the reason line under the bar. */
  function heldState(): { label: string; reason: string | null } {
    if (pausedAll) return { label: "Paused", reason: null };
    if (diskFull) return { label: diskFull.kind === "not_writable" ? "Can't save" : "Disk full", reason: diskFull.message };
    if (gpuPaused) return { label: "Paused", reason: "Waiting for another app to free up the graphics card." };
    return { label: "Preparing", reason: null };
  }

  /** The speed stat (per the setting), or null. `made` scales parts to audio. */
  function speedStatFor(rate: number | null | undefined): { label: string; value: string } | null {
    if (speedStat === "off" || !rate || rate <= 0) return null;
    if (speedStat === "parts") {
      const perMin = rate * 60;
      return { label: "Parts per minute", value: perMin < 10 ? perMin.toFixed(1) : String(Math.round(perMin)) };
    }
    if (!made) return null;
    const x = rate * made.avgChunkS;
    if (!Number.isFinite(x) || x <= 0) return null;
    return speedStat === "audio"
      ? { label: "Audio per minute", value: formatAudioPerMinute(x) }
      : { label: "Speed", value: `${x.toFixed(1)}× real time` };
  }

  function bannerBar(pct: number, eta: string | null, label: string, reason: string | null, what: string) {
    return (
      <div className="dl-hero-bar">
        <div className="dl-hero-bar-row">
          <span className="dl-hero-state">{label}</span>
          <span className="dl-hero-pct">{pct}%</span>
        </div>
        <progress
          className="dl-progress"
          max={100}
          value={pct}
          aria-label={`Preparing progress for ${what}`}
          aria-valuetext={`${pct} percent${eta ? `, ${eta} left` : ""}`}
        />
        {reason && (
          <div className="dl-hero-reason">
            <span>{reason}</span>
          </div>
        )}
      </div>
    );
  }

  function pauseButton() {
    return (
      <button
        type="button"
        className="dl-hero-pause"
        aria-label={pausedAll ? "Resume preparing" : "Pause preparing"}
        title={pausedAll ? "Resume" : "Pause all"}
        onClick={() => void run("", () => setPaused(!pausedAll))}
      >
        {pausedAll ? <IconPlay /> : <IconPause />}
      </button>
    );
  }


  /** Several books at once: one banner holding all of them. A one-line
   * header (name, held state, optional speed, pause-all), then every book's
   * own row (progress, time left, retry, menu) on the page's row grid. */
  function groupBanner(books: GenerationItem[]) {
    const { label, reason } = heldState();
    const held = label !== "Preparing";

    // No combined bar or "all done in" here: the set of books being prepared
    // changes as each one finishes and the next starts at 0%, so any total
    // over it jumps backwards. Each row's own bar is the stable measure; the
    // header only names the group and says when it's held.
    const n = books.length;
    const stats: { label: string; value: string }[] = [];
    const speed = held ? null : speedStatFor(generation?.rate_chunks_per_s);
    if (speed) stats.push(speed);

    return (
      <section className="dl-hero dl-hero-group" aria-label="Preparing now">
        <div className="dl-group-head">
          <div className="dl-group-heading">
            {/* Reads like the sections below it ("Up next 7"): the banner is
                the Preparing section, raised. */}
            <h2 className="dl-hero-title dl-hero-group-title" aria-label={`${held ? label : "Preparing"}, ${n} books`}>
              {held ? label : "Preparing"} <span className="dl-count">{n}</span>
            </h2>
            {reason && <div className="dl-hero-reason dl-group-held">{reason}</div>}
          </div>
          {stats.length > 0 && (
            <div className="dl-stats">
              {stats.map((st) => (
                <Stat key={st.label} label={st.label} value={st.value} />
              ))}
            </div>
          )}
          {pauseButton()}
        </div>
        <ul className="dl-list dl-hero-list" aria-label="Books being prepared">
          {books.map(preparingRow)}
        </ul>
      </section>
    );
  }

  function banner(item: GenerationItem) {
    const info = docInfo(item.doc_id);
    const pct = percent(item);
    const eta = formatSpan(item.eta_s);
    const { label, reason } = heldState();
    const held = label !== "Preparing";

    const stats: { label: string; value: string }[] = [];
    if (made?.totalS != null) {
      const a = formatSpan(made.madeS);
      const b = formatSpan(made.totalS);
      if (a && b) stats.push({ label: "Prepared", value: `${a} of ${b}` });
    }
    if (stats.length === 0 && item.total > 0) {
      stats.push({
        label: "Prepared",
        value: `${item.ready.toLocaleString()} of ${item.total.toLocaleString()} parts`,
      });
    }
    if (eta && heroActive && !held) stats.push({ label: "Time left", value: eta });
    const speed = heroActive && !held ? speedStatFor(generation?.rate_chunks_per_s) : null;
    if (speed) stats.push(speed);
    // Steam's download banner: the book's art fills the band and fades into
    // the dark side where the stats are.
    const coverUrl = info?.has_cover ? api.docCoverUrl(item.doc_id) : null;

    return (
      <section className={`dl-hero${coverUrl ? " has-cover" : ""}`} aria-label="Preparing now" data-doc-id={item.doc_id}>
        {coverUrl && (
          <span className="dl-hero-bgwrap" aria-hidden="true">
            <img
              className="dl-hero-bg"
              src={coverUrl}
              alt=""
              onError={(e) => {
                e.currentTarget.style.display = "none";
              }}
            />
          </span>
        )}
        <div className="dl-hero-main">
          <div className="dl-hero-cover">
            <CoverThumb docId={item.doc_id} src={api.docCoverUrl(item.doc_id)} hasCover={info?.has_cover ?? false} />
          </div>
          <div className="dl-hero-text">
            <button type="button" className="dl-hero-title" title={item.title} onClick={() => onSelect(item.doc_id)}>
              {item.title}
            </button>
            {info?.author && <div className="dl-hero-author">{info.author}</div>}
            {item.failed > 0 && (
              <div className="dl-failed">
                {partsText(item.failed)}
                <button type="button" className="dl-link" onClick={() => void run(item.doc_id, () => retry(item.doc_id))}>
                  Retry
                </button>
              </div>
            )}
            {rowError?.id === item.doc_id && (
              <div className="dl-error" role="alert">
                {rowError.message}
              </div>
            )}
          </div>
          {stats.length > 0 && (
            <div className="dl-stats">
              {stats.map((s) => (
                <Stat key={s.label} label={s.label} value={s.value} />
              ))}
            </div>
          )}
        </div>
        {bannerBar(pct, eta, label, reason, item.title)}
        <div className="dl-hero-actions">
          {menuFor(item, items.indexOf(item))}
          {pauseButton()}
        </div>
      </section>
    );
  }


  const loaded = generation != null;
  const nothing = loaded && allItems.length === 0;
  const detailsItem = failedItems.find((i) => i.doc_id === detailsFor) ?? null;

  const tools = (
    <div className="dl-toolbar-actions">
      {saver && !(pool?.reason === "cpu" && saver.settings.parallel_prepare == null) && (
        <EnginesButton saver={saver} pool={pool} />
      )}
      <button type="button" className="dl-ghost" onClick={chooseBooks}>
        Choose books
      </button>
      {onOpenQueueSettings && (
        <button
          type="button"
          className="dl-cog"
          aria-label="Queue settings"
          title="Queue settings"
          onClick={onOpenQueueSettings}
        >
          <IconNavSettings />
        </button>
      )}
    </div>
  );

  return (
    <>
    {header?.(tools)}
    <div className="library-panel dl-page">
      {!header && <div className="dl-toolbar">{tools}</div>}
      {busy && (
        <p className="dl-summary">
          {`${items.length} in the queue${
            pausedAll
              ? " · Paused"
              : `${atOnce > 1 ? ` · ${atOnce} at once` : ""}${engineCount ? ` · ${engines(engineCount)}` : ""}${
                  engineCount && pool?.reason === "busy" ? ` while ${busyName(pool)} uses the graphics card` : ""
                }`
          }`}
        </p>
      )}

      {diskFull && !busy && (
        <p className="dl-disk-full" role="alert">
          {diskFull.message}
        </p>
      )}

      <div className="visually-hidden" role="status" aria-live="polite">
        {announcement}
      </div>

      {!loaded && <p className="library-tab-message">Loading…</p>}

      {group ? groupBanner(preparing) : hero && banner(hero)}

      {busy && (
        <section className="dl-section" aria-label="Up next">
          <SectionHeader title="Up next" count={upNext.length} />
          {upNext.length > 0 ? (
            <ul className="dl-list">{upNext.map(upNextRow)}</ul>
          ) : (
            <p className="dl-none">Nothing up next</p>
          )}
        </section>
      )}

      {failedItems.length > 0 && (
        <section className="dl-section" aria-label="Couldn't finish">
          <SectionHeader title="Couldn't finish" count={failedItems.length} />
          <ul className="dl-list">{failedItems.map(failedRow)}</ul>
        </section>
      )}

      {detailsItem && <FailedPartsDialog item={detailsItem} onClose={() => setDetailsFor(null)} />}

      {nothing && (
        <div className="dl-empty">
          <h2 className="dl-empty-title">Nothing in the queue</h2>
          <p className="dl-empty-text">Choose books to prepare them for listening, or to send them to your phone.</p>
          <button type="button" className="dl-ghost" onClick={chooseBooks}>
            Choose books
          </button>
        </div>
      )}

      {completed.length > 0 && (
        <section className="dl-section" aria-label="Completed">
          <SectionHeader
            title="Completed"
            count={completed.length}
            action={
              <button type="button" className="dl-link" onClick={clearCompleted}>
                Clear all
              </button>
            }
          />
          <ul className="dl-list">
            {completed.map(({ doc }) => (
              <Row
                key={doc.id}
                docId={doc.id}
                title={doc.title}
                meta={doc.author ?? ""}
                hasCover={doc.has_cover}
                current={doc.id === currentDocId}
                onOpen={() => onSelect(doc.id)}
                trailing={<span className="dl-prepared">{formatPrepared(doc.prepared_at as string)}</span>}
              />
            ))}
          </ul>
        </section>
      )}
    </div>
    </>
  );
}
