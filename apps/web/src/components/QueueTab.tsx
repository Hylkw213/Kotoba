import { useCallback, useEffect, useId, useRef, useState } from "react";
import type { KeyboardEvent as ReactKeyboardEvent } from "react";
import * as api from "../api/client";
import type { GenerationItem } from "../api/types";
import { useReaderStore } from "../store/reader";
import { CoverThumb } from "./CoverThumb";
import { IconEllipsis } from "./icons";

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
            aria-label={`Preparing progress for ${title}`}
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

/** The Queue page: books being prepared and the ones up next. Finished
 * audio lives in the Library (Prepared) and in Settings → Storage. */
export function QueueTab({
  currentDocId,
  onSelect,
  onChooseBooks,
}: {
  currentDocId: string | null;
  onSelect: (docId: string) => void;
  /** Navigate to All books; the page then asks the library to start selecting. */
  onChooseBooks?: () => void;
}) {
  const documents = useReaderStore((s) => s.documents);
  const generation = useReaderStore((s) => s.generation);
  const enqueueBatch = useReaderStore((s) => s.enqueueGenerationBatch);
  const dequeue = useReaderStore((s) => s.dequeueGeneration);
  const reorder = useReaderStore((s) => s.reorderGeneration);
  const setPaused = useReaderStore((s) => s.setDownloadsPaused);
  const refreshGeneration = useReaderStore((s) => s.refreshGeneration);
  const saveSettings = useReaderStore((s) => s.saveSettings);

  const [rowError, setRowError] = useState<{ id: string; message: string } | null>(null);
  const [announcement, setAnnouncement] = useState("");
  const mounted = useRef(true);

  const items = generation?.items ?? [];
  const busy = items.length > 0;

  useEffect(() => {
    mounted.current = true;
    void refreshGeneration?.();
    return () => {
      mounted.current = false;
    };
  }, [refreshGeneration]);

  // Announce books that left the queue because they finished (not removed).
  const prevItems = useRef<Map<string, string>>(new Map());
  const removed = useRef<Set<string>>(new Set());
  useEffect(() => {
    if (!generation) return;
    const now = new Map(generation.items.map((i) => [i.doc_id, i.title]));
    for (const [id, title] of prevItems.current) {
      if (now.has(id)) continue;
      if (removed.current.delete(id)) continue;
      setAnnouncement(`Finished preparing: ${title}`);
    }
    prevItems.current = now;
  }, [generation]);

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

  const pausedAll = generation?.downloads_paused ?? false;
  const gpuPaused = generation?.paused ?? false;

  // Failed books need a look; the rest are in the normal flow.
  const attention = items.filter((i) => i.failed > 0);
  const flow = items.filter((i) => i.failed === 0);
  const preparing = flow.filter((i) => i.state === "generating");
  const upNext = flow.filter((i) => i.state !== "generating");

  const summary: string[] = [];
  if (pausedAll && busy) summary.push("Paused");
  if (preparing.length > 0) summary.push(`${preparing.length} preparing`);
  if (upNext.length > 0) summary.push(`${upNext.length} up next`);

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
      status = `#${index + 1}`;
    }
    const showBar = item.failed === 0 && (isActive || pct > 0);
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

  const loaded = generation != null;
  const nothing = loaded && items.length === 0;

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
            : "Preparing is paused in Settings."}
        </p>
      )}

      {busy && !gpuPaused && generation?.gpu_mode === "balanced" && (
        <p className="dl-note dl-note-action">
          <span>Books are only prepared in Full GPU mode. Balanced mode prepares just what you&rsquo;re playing.</span>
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

      {!loaded && <p className="library-tab-message">Loading…</p>}

      {attention.length > 0 && (
        <Section title="Needs attention" count={attention.length}>
          {attention.map(queueRow)}
        </Section>
      )}

      {preparing.length > 0 && (
        <Section title="Preparing" count={preparing.length}>
          {preparing.map(queueRow)}
        </Section>
      )}

      {upNext.length > 0 && (
        <Section title="Up next" count={upNext.length}>
          {upNext.map(queueRow)}
        </Section>
      )}

      {nothing && (
        <div className="dl-empty">
          <h2 className="dl-empty-title">Nothing in the queue</h2>
          <p className="dl-empty-text">Choose books to prepare them for listening, or to send them to your phone.</p>
          <button type="button" className="dl-ghost" onClick={chooseBooks}>
            Choose books
          </button>
        </div>
      )}
    </div>
  );
}
