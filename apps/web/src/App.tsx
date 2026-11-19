import { useEffect, useRef, useState, type CSSProperties } from "react";
import { useReaderStore } from "./store/reader";
import { docEventsUrl, globalEventsUrl, subscribeToEvents } from "./api/sse";
import type {
  CoverReadyEvent,
  DocPositionEvent,
  EngineStatusEvent,
  ExtractDoneEvent,
  ExtractFailedEvent,
  ExtractProgressEvent,
  GenerationQueueEvent,
} from "./api/types";
import { StatusBanner } from "./components/StatusBanner";
import { Upload } from "./components/Upload";
import { Library } from "./components/Library";
import { LibraryTab } from "./components/LibraryTab";
import { DownloadsTab } from "./components/DownloadsTab";
import { Trash } from "./components/Trash";
import { GenerationPanel } from "./components/GenerationPanel";
import { IconMenu, IconSidebar } from "./components/icons";
import { Reader } from "./components/Reader";
import { PlayerBar } from "./components/PlayerBar";
import { PlayerProvider, usePlayer } from "./player/PlayerContext";
import { SettingsDialog } from "./components/SettingsDialog";
import { PhonePanel } from "./components/PhonePanel";
import { phoneBridge } from "./lib/desktop";
import { PanelDivider } from "./components/PanelDivider";
import { SIDEBAR_SIZE, SIDEBAR_WIDTH_KEY, loadStoredWidth, storeWidth } from "./lib/panelResize";
import { loadStoredSidebarTab, storeSidebarTab, type SidebarTab } from "./lib/sidebarTab";
import "./settings.css";
import "./generation.css";

/** Releasing a sidebar drag narrower than this snaps it closed. */
const SIDEBAR_COLLAPSE_BELOW = 140;

function parseDocIdFromHash(hash: string): string | null {
  const m = hash.match(/^#\/doc\/([^/]+)$/);
  return m ? decodeURIComponent(m[1]) : null;
}

function navigateToDoc(docId: string) {
  window.location.hash = `#/doc/${encodeURIComponent(docId)}`;
}

/** The full player bar, docked at the bottom of the library view while a
 * book is loaded (the `PlayerProvider` sits above both views). Publishes its
 * measured height as `--library-player-h` so the library grid can pad for it. */
function LibraryPlayer({ docId }: { docId: string }) {
  const player = usePlayer();
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const root = document.documentElement;
    const publish = () => root.style.setProperty("--library-player-h", `${el.offsetHeight}px`);
    publish();
    if (typeof ResizeObserver === "undefined") return () => root.style.removeProperty("--library-player-h");
    const ro = new ResizeObserver(publish);
    ro.observe(el);
    return () => {
      ro.disconnect();
      root.style.removeProperty("--library-player-h");
    };
  }, []);
  return (
    <div className="library-player-dock" ref={ref}>
      <PlayerBar
        showRecenter={false}
        onOpenReader={() => {
          player.recenter();
          navigateToDoc(docId);
        }}
      />
    </div>
  );
}

export default function App() {
  const [hashDocId, setHashDocId] = useState(() => parseDocIdFromHash(window.location.hash));
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [phoneOpen, setPhoneOpen] = useState(false);
  // "Documents" (upload + the cover-grid of ad-hoc uploads) is the
  // default -- "Library" (the auto-imported contents of the folder
  // configured in Settings) persists across sessions once chosen (see
  // lib/sidebarTab.ts).
  const [sidebarTab, setSidebarTab] = useState<SidebarTab>(() => loadStoredSidebarTab());

  function selectSidebarTab(tab: SidebarTab): void {
    setSidebarTab(tab);
    storeSidebarTab(tab);
  }

  // Trash lives in the header's overflow menu rather than beside
  // "Documents"/"Library": it's a recovery view you visit rarely, and a
  // third permanent tab gave it more prominence than the two you actually
  // read from. Closing it returns to whichever real tab you came from
  // (`storeSidebarTab` deliberately never persists "trash" -- see
  // lib/sidebarTab.ts -- so a reload can't strand you here either).
  const [overflowOpen, setOverflowOpen] = useState(false);
  const overflowRef = useRef<HTMLDivElement | null>(null);
  // "Generation" (see below) is reached from the same overflow menu and
  // must never become the remembered "real" tab either, for the same
  // reason "trash" doesn't.
  const isOverflowTab = (tab: SidebarTab) => tab === "trash" || tab === "generation";
  const lastRealTab = useRef<SidebarTab>(isOverflowTab(sidebarTab) ? "documents" : sidebarTab);
  if (!isOverflowTab(sidebarTab)) lastRealTab.current = sidebarTab;

  useEffect(() => {
    if (!overflowOpen) return;
    function onPointerDown(e: MouseEvent): void {
      if (overflowRef.current && !overflowRef.current.contains(e.target as Node)) {
        setOverflowOpen(false);
      }
    }
    function onKeyDown(e: KeyboardEvent): void {
      if (e.key === "Escape") setOverflowOpen(false);
    }
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [overflowOpen]);

  function closeDocumentView(): void {
    window.location.hash = "";
    setHashDocId(null);
  }

  // Resizable sidebar: display preference only, so the width persists to
  // localStorage (see lib/panelResize.ts), not the backend. The inline
  // `flex: 0 1 <width>px` makes the stored width the panel's PREFERRED
  // size while still letting it shrink on a narrow window (see the
  // `.sidebar` CSS comment) instead of overflowing the viewport.
  const appRef = useRef<HTMLDivElement>(null);
  const sidebarRef = useRef<HTMLElement>(null);
  const [sidebarWidth, setSidebarWidth] = useState(() => loadStoredWidth(SIDEBAR_WIDTH_KEY, SIDEBAR_SIZE));

  const loadLibrary = useReaderStore((s) => s.loadLibrary);
  const openDocument = useReaderStore((s) => s.openDocument);
  const onExtractProgress = useReaderStore((s) => s.onExtractProgress);
  const onExtractDone = useReaderStore((s) => s.onExtractDone);
  const onExtractFailed = useReaderStore((s) => s.onExtractFailed);
  const onLibraryExtractProgress = useReaderStore((s) => s.onLibraryExtractProgress);
  const onLibraryExtractDone = useReaderStore((s) => s.onLibraryExtractDone);
  const onLibraryExtractFailed = useReaderStore((s) => s.onLibraryExtractFailed);
  const onCoverReady = useReaderStore((s) => s.onCoverReady);
  const onDocPosition = useReaderStore((s) => s.onDocPosition);
  const loadEngines = useReaderStore((s) => s.loadEngines);
  const applyEngineStatus = useReaderStore((s) => s.applyEngineStatus);
  const engines = useReaderStore((s) => s.engines);
  const refreshGeneration = useReaderStore((s) => s.refreshGeneration);
  const applyGenerationState = useReaderStore((s) => s.applyGenerationState);
  const generation = useReaderStore((s) => s.generation);
  const currentDocId = useReaderStore((s) => s.currentDocId);
  const loadedDocIdRef = useRef(currentDocId);
  loadedDocIdRef.current = currentDocId;
  const focusMode = useReaderStore((s) => s.focusMode);
  const setFocusMode = useReaderStore((s) => s.setFocusMode);
  const sidebarCollapsed = useReaderStore((s) => s.sidebarCollapsed);
  const setSidebarCollapsed = useReaderStore((s) => s.setSidebarCollapsed);
  const activeEngineId = useReaderStore((s) => s.currentDoc?.engine_id ?? null);

  // The overflow menu's live "Generation · 17%" badge -- only shown while
  // something is actually being worked on (the scheduler can be idle with a
  // non-empty queue, e.g. paused, or busy with a playing doc that isn't
  // queued at all -- see `GenerationItem.state`'s docstring in api/types.ts),
  // so an absent active item means no badge rather than a stale "0%".
  const activeGenerationItem = generation?.items.find((i) => i.state === "generating");
  const generationBadge =
    activeGenerationItem != null ? ` · ${Math.round(activeGenerationItem.fraction * 100)}%` : "";

  useEffect(() => {
    void loadLibrary();
    void loadEngines();
    // Seeds the overflow menu's live "Generation · N%" badge before the
    // user ever opens the panel itself -- the panel's own poll (see
    // `GenerationPanel.tsx`) only starts once it's mounted.
    void refreshGeneration();
  }, [loadLibrary, loadEngines, refreshGeneration]);

  // Hash-based routing (`#/doc/<id>`) — no router library, per the plan.
  useEffect(() => {
    function onHashChange() {
      setHashDocId(parseDocIdFromHash(window.location.hash));
    }
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);

  // The hash says which book is VISIBLE in the reader; the store's
  // `currentDocId` says which is LOADED (and playing). Leaving the reader
  // (empty hash) keeps the book loaded for the mini player; opening a
  // different one replaces it; re-opening the loaded one is a no-op.
  useEffect(() => {
    if (!hashDocId) return;
    if (loadedDocIdRef.current === hashDocId) return;
    void openDocument(hashDocId);
  }, [hashDocId, openDocument]);

  // Global SSE: one `engine.status` event per engine (see the pinned M3
  // contract) — merged into the `engines` list seeded from `GET
  // /api/engines`. The PlayerBar's engine/voice selector and StatusBanner
  // both read from this.
  useEffect(() => {
    const sub = subscribeToEvents(globalEventsUrl(), {
      "engine.status": (evt: EngineStatusEvent) => applyEngineStatus(evt),
      // The payload IS the full `GenerationState` (see `routers/
      // generation.py`), so this is a plain replace, same as
      // `applyEngineStatus` above -- no follow-up GET. Keeps the overflow
      // menu's badge (and, while it's open, `GenerationPanel`) live the
      // instant a queue mutation happens anywhere (another tab, the
      // library card's menu, the panel itself).
      "generation.queue": (evt: GenerationQueueEvent) => applyGenerationState(evt),
      // Extraction, for EVERY document (not just whichever one is open --
      // see the per-doc subscription below for that) -- what lets
      // `Library.tsx`'s grid show a live stage/pct for every extracting
      // card, and flip a card to "ready"/"failed" on its own once the
      // background job finishes, even for a document nobody ever opened
      // (e.g. a 60-book library sync). `data.doc_id` is only present on
      // this topic (see `ExtractProgressEvent` in `api/types.ts`).
      "extract.progress": (data: ExtractProgressEvent) =>
        data.doc_id && onLibraryExtractProgress(data.doc_id, data.stage, data.pct),
      "extract.done": (data: ExtractDoneEvent) => void onLibraryExtractDone(data.doc_id),
      "extract.failed": (data: ExtractFailedEvent) => onLibraryExtractFailed(data.doc_id, data.error),
      // The cover thumbnail lands on disk sometime AFTER `extract.done`
      // (its own step, past the point `onLibraryExtractDone`'s refetch
      // already ran) -- only published when a cover was actually written,
      // so there's no "missing cover" case to also handle here.
      "cover.ready": (data: CoverReadyEvent) => onCoverReady(data.doc_id),
      // Another client moved a reading position: patch the library card.
      "doc.position": (data: DocPositionEvent) => onDocPosition(data),
    });
    return () => sub.close();
  }, [
    applyEngineStatus,
    applyGenerationState,
    onLibraryExtractProgress,
    onLibraryExtractDone,
    onLibraryExtractFailed,
    onCoverReady,
    onDocPosition,
  ]);

  // Per-doc SSE: extraction progress for whichever document is open.
  useEffect(() => {
    if (!currentDocId) return;
    const docId = currentDocId;
    const sub = subscribeToEvents(docEventsUrl(docId), {
      "extract.progress": (data: ExtractProgressEvent) =>
        onExtractProgress(docId, data.stage, data.pct),
      "extract.done": (_data: ExtractDoneEvent) => void onExtractDone(docId),
      "extract.failed": (data: ExtractFailedEvent) => onExtractFailed(docId, data.error),
    });
    return () => sub.close();
  }, [currentDocId, onExtractProgress, onExtractDone, onExtractFailed]);

  // With no document open there's nothing for the main panel to show, so
  // the sidebar (Documents / Library grid) takes the whole page instead of
  // leaving an empty reader beside it -- the divider and <main> aren't
  // rendered at all. The stored sidebar width only applies once a
  // document is open.
  const fullPage = !hashDocId;
  const showLibraryPlayer = fullPage && !!currentDocId;
  // Focus mode (`f` / the ⤢ button, see store.focusMode): with a document
  // open, drop the sidebar and its divider entirely so <main> is the
  // whole page. Reader.tsx hides the chapter list for the same flag.
  const focused = !fullPage && focusMode;
  // The sidebar alone hidden (`b` / the header button), chapter list kept.
  // Never applies with no document open, or the page would be empty.
  const collapsed = !fullPage && !focused && sidebarCollapsed;
  const hideSidebar = focused || collapsed;

  return (
    <PlayerProvider>
    <div className={`app${focused ? " app-focus" : ""}${showLibraryPlayer ? " has-library-player" : ""}${collapsed ? " app-sidebar-collapsed" : ""}`} ref={appRef}>
      <aside
        className={`sidebar${fullPage ? " sidebar-full" : ""}${hideSidebar ? " sidebar-hidden" : ""}`}
        ref={sidebarRef}
        aria-hidden={hideSidebar || undefined}
        inert={hideSidebar || undefined}
        style={
          fullPage
            ? { flex: "1 1 auto", minWidth: 0 }
            : hideSidebar
              ? { flex: "0 0 0px", minWidth: 0 }
              : { flex: `0 1 ${sidebarWidth}px`, minWidth: 0 }
        }
      >
        <div
          className="sidebar-inner"
          style={fullPage ? undefined : ({ "--sidebar-w": `${sidebarWidth}px` } as CSSProperties)}
        >
        <div className="sidebar-header">
          <div className="sidebar-header-row">
            <h1>Local Speechify</h1>
            <div className="sidebar-header-actions">
            {!fullPage && (
              <button
                type="button"
                className="settings-trigger"
                aria-label="Hide sidebar"
                title="Hide sidebar (b)"
                aria-expanded={true}
                onClick={() => setSidebarCollapsed(true)}
              >
                <IconSidebar />
              </button>
            )}
            <div className="sidebar-overflow" ref={overflowRef}>
              <button
                type="button"
                className="settings-trigger"
                aria-label="More"
                title="More"
                aria-haspopup="true"
                aria-expanded={overflowOpen}
                onClick={() => setOverflowOpen((open) => !open)}
              >
                <IconMenu />
              </button>
              {overflowOpen && (
                <div className="sidebar-overflow-dropdown" role="menu">
                  {/* Above Settings, per the spec: it's the thing a user
                      opting a book into generation actually wants to check
                      on, more often than they want Settings itself. */}
                  <button
                    type="button"
                    className="library-item-menu-item"
                    data-action="generation"
                    onClick={() => {
                      setOverflowOpen(false);
                      selectSidebarTab("generation");
                    }}
                  >
                    <span className="library-item-menu-item-icon" aria-hidden="true">
                      ◉
                    </span>
                    {`Generation${generationBadge}`}
                  </button>
                  <button
                    type="button"
                    className="library-item-menu-item"
                    data-action="settings"
                    onClick={() => {
                      setOverflowOpen(false);
                      setSettingsOpen(true);
                    }}
                  >
                    <span className="library-item-menu-item-icon" aria-hidden="true">
                      ⚙
                    </span>
                    Settings
                  </button>
                  {phoneBridge() && (
                    <button
                      type="button"
                      className="library-item-menu-item"
                      data-action="phone"
                      onClick={() => {
                        setOverflowOpen(false);
                        setPhoneOpen(true);
                      }}
                    >
                      <span className="library-item-menu-item-icon" aria-hidden="true">
                        ☎
                      </span>
                      Phone
                    </button>
                  )}
                  {/* No "close trash" counterpart here -- the panel's own
                      ✕ is the way out, and two controls for one action
                      just made the menu ambiguous. */}
                  <button
                    type="button"
                    className="library-item-menu-item"
                    data-action="trash"
                    onClick={() => {
                      setOverflowOpen(false);
                      selectSidebarTab("trash");
                    }}
                  >
                    <span className="library-item-menu-item-icon" aria-hidden="true">
                      🗑
                    </span>
                    Trash
                  </button>
                </div>
              )}
            </div>
            </div>
          </div>
        </div>
        <StatusBanner engines={engines} activeEngineId={activeEngineId} />

        <div className="sidebar-tabs" role="tablist">
          <button
            type="button"
            role="tab"
            aria-selected={sidebarTab === "documents"}
            className={`sidebar-tab${sidebarTab === "documents" ? " active" : ""}`}
            onClick={() => selectSidebarTab("documents")}
          >
            Documents
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={sidebarTab === "library"}
            className={`sidebar-tab${sidebarTab === "library" ? " active" : ""}`}
            onClick={() => selectSidebarTab("library")}
          >
            Library
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={sidebarTab === "downloads"}
            className={`sidebar-tab${sidebarTab === "downloads" ? " active" : ""}`}
            onClick={() => selectSidebarTab("downloads")}
          >
            Downloads
          </button>
        </div>

        {sidebarTab === "documents" ? (
          <div className="library-panel">
            <Upload onUploaded={(docId) => navigateToDoc(docId)} />
            <Library
              currentDocId={hashDocId}
              onSelect={(docId) => navigateToDoc(docId)}
              filter={(d) => d.library_book_id == null}
            />
          </div>
        ) : sidebarTab === "library" ? (
          <LibraryTab
            currentDocId={hashDocId}
            onSelect={(docId) => navigateToDoc(docId)}
            onOpenSettings={() => setSettingsOpen(true)}
          />
        ) : sidebarTab === "downloads" ? (
          <DownloadsTab currentDocId={hashDocId} onSelect={(docId) => navigateToDoc(docId)} />
        ) : sidebarTab === "generation" ? (
          <div className="library-panel">
            <div className="sidebar-subheader">
              <h2>Generation</h2>
              <button
                type="button"
                className="sidebar-subheader-close"
                aria-label="Close generation"
                onClick={() => selectSidebarTab(lastRealTab.current)}
              >
                ✕
              </button>
            </div>
            <GenerationPanel onOpenSettings={() => setSettingsOpen(true)} />
          </div>
        ) : (
          <div className="library-panel">
            <div className="sidebar-subheader">
              <h2>Trash</h2>
              <button
                type="button"
                className="sidebar-subheader-close"
                aria-label="Close trash"
                onClick={() => selectSidebarTab(lastRealTab.current)}
              >
                ✕
              </button>
            </div>
            <Trash />
          </div>
        )}
        </div>
      </aside>
      {!fullPage && (
        <>
          {!hideSidebar && (
            <PanelDivider
              panelRef={sidebarRef}
              containerRef={appRef}
              size={SIDEBAR_SIZE}
              onResize={setSidebarWidth}
              onDragEnd={(px) => storeWidth(SIDEBAR_WIDTH_KEY, px)}
              collapseBelow={SIDEBAR_COLLAPSE_BELOW}
              onCollapse={() => {
                // Snap closed; put the live width back to the stored one
                // so reopening restores it instead of the dragged sliver.
                setSidebarWidth(loadStoredWidth(SIDEBAR_WIDTH_KEY, SIDEBAR_SIZE));
                setSidebarCollapsed(true);
              }}
            />
          )}
          <main className="main">
            <button
              type="button"
              className="reader-focus-button"
              aria-label={focusMode ? "Leave focus mode" : "Focus mode: hide sidebar and chapters"}
              aria-pressed={focusMode}
              title={focusMode ? "Leave focus mode (Esc)" : "Focus mode (f)"}
              onClick={() => setFocusMode(!focusMode)}
            >
              {focusMode ? "⤡" : "⤢"}
            </button>
            <button
              type="button"
              className="reader-close-button"
              aria-label="Close document"
              title="Close document"
              onClick={closeDocumentView}
            >
              ×
            </button>
            <Reader />
          </main>
        </>
      )}
      {collapsed && (
        <button
          type="button"
          className="sidebar-hamburger"
          aria-label="Show sidebar"
          title="Show sidebar (b)"
          aria-expanded={false}
          onClick={() => setSidebarCollapsed(false)}
        >
          <IconMenu />
        </button>
      )}
      {showLibraryPlayer && currentDocId && <LibraryPlayer docId={currentDocId} />}
      {settingsOpen && <SettingsDialog onClose={() => setSettingsOpen(false)} />}
      {phoneOpen && <PhonePanel onClose={() => setPhoneOpen(false)} />}
    </div>
    </PlayerProvider>
  );
}
