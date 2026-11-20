import { useEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { useReaderStore } from "./store/reader";
import { docEventsUrl, globalEventsUrl, subscribeToEvents } from "./api/sse";
import type {
  CoverReadyEvent,
  Document,
  DocPositionEvent,
  EngineStatusEvent,
  ExtractDoneEvent,
  ExtractFailedEvent,
  ExtractProgressEvent,
  GenerationQueueEvent,
} from "./api/types";
import { BannerContext, BannerSlot } from "./components/bannerSlot";
import { StatusBanner } from "./components/StatusBanner";
import { Upload } from "./components/Upload";
import { Library } from "./components/Library";
import { LibraryTab } from "./components/LibraryTab";
import { DownloadsTab } from "./components/DownloadsTab";
import { Trash } from "./components/Trash";
import { GenerationPanel } from "./components/GenerationPanel";
import {
  IconClose,
  IconCollapse,
  IconExpand,
  IconMenu,
  IconNavBooks,
  IconNavDownloads,
  IconNavPhone,
  IconNavSettings,
  IconNavTrash,
  IconNavUploads,
  IconSidebar,
} from "./components/icons";
import { SearchField } from "./components/SearchField";
import { ShellActionsContext } from "./shellActions";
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

/** One row of the nav: 16px icon + label; `aria-current` marks the page. */
function NavItem({
  icon,
  label,
  current = false,
  onClick,
  action,
}: {
  icon: ReactNode;
  label: string;
  current?: boolean;
  onClick: () => void;
  action: string;
}) {
  return (
    <button
      type="button"
      className={`nav-item${current ? " active" : ""}`}
      aria-current={current ? "page" : undefined}
      data-action={action}
      onClick={onClick}
    >
      {icon}
      <span className="nav-label">{label}</span>
    </button>
  );
}

/** Page title row (28px) with optional tools (search) at the right. */
function PageHeader({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <>
    <div className="page-header">
      <h1 className="page-title">{title}</h1>
      {children && <div className="page-header-tools">{children}</div>}
    </div>
    <BannerSlot />
    </>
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

  // Search box on the Uploads page (the Library page owns its own, see
  // LibraryTab). Beside the reader it stays empty.
  const [uploadsQuery, setUploadsQuery] = useState("");

  function closeDocumentView(): void {
    window.location.hash = "";
    setHashDocId(null);
  }

  // What descendants (the player bar) can ask of the shell. Only calls
  // stable state setters, so the value never changes identity.
  const shellActions = useMemo(
    () => ({
      openGeneration: () => {
        window.location.hash = "";
        setHashDocId(null);
        setSidebarTab("generation");
      },
    }),
    [],
  );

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
  const currentDocId = useReaderStore((s) => s.currentDocId);
  const loadedDocIdRef = useRef(currentDocId);
  loadedDocIdRef.current = currentDocId;
  const focusMode = useReaderStore((s) => s.focusMode);
  const setFocusMode = useReaderStore((s) => s.setFocusMode);
  const sidebarCollapsed = useReaderStore((s) => s.sidebarCollapsed);
  const setSidebarCollapsed = useReaderStore((s) => s.setSidebarCollapsed);
  const activeEngineId = useReaderStore((s) => s.currentDoc?.engine_id ?? null);

  useEffect(() => {
    void loadLibrary();
    void loadEngines();
    // Seeds the library cards' "Making audio" rings before the user ever
    // opens the Generation view -- the panel's own poll (see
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
      // `applyEngineStatus` above -- no follow-up GET. Keeps the library cards'
      // rings (and, while it's open, `GenerationPanel`) live the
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
  // the library page (nav + book grid) takes the whole page instead of
  // leaving an empty reader beside it -- the divider and <main> aren't
  // rendered at all. The stored sidebar width only applies once a
  // document is open.
  const fullPage = !hashDocId;
  const showLibraryPlayer = fullPage && !!currentDocId;
  // Focus mode (`f` / the expand button, see store.focusMode): with a document
  // open, drop the sidebar and its divider entirely so <main> is the
  // whole page. Reader.tsx hides the chapter list for the same flag.
  const focused = !fullPage && focusMode;
  // The sidebar alone hidden (`b` / the header button), chapter list kept.
  // Never applies with no document open, or the page would be empty.
  const collapsed = !fullPage && !focused && sidebarCollapsed;
  const hideSidebar = focused || collapsed;


  const uploadsFilter = (d: Document) =>
    d.library_book_id == null &&
    (!uploadsQuery.trim() || d.title.toLowerCase().includes(uploadsQuery.trim().toLowerCase()));

  const openTrash = () => selectSidebarTab("trash");
  const phoneAvailable = phoneBridge() != null;

  /** The body of whichever tab is selected. `full` is the library page;
   * otherwise it is the narrow list beside the reader. */
  function tabContent(full: boolean): ReactNode {
    switch (sidebarTab) {
      case "documents":
        return (
          <>
            {full && (
              <PageHeader title="Uploads">
                <SearchField value={uploadsQuery} onChange={setUploadsQuery} label="Search uploads" />
              </PageHeader>
            )}
            <div className="library-panel">
              <Upload onUploaded={(docId) => navigateToDoc(docId)} />
              <Library
                currentDocId={hashDocId}
                onSelect={(docId) => navigateToDoc(docId)}
                filter={uploadsFilter}
              />
            </div>
          </>
        );
      case "library":
        return (
          <LibraryTab
            currentDocId={hashDocId}
            onSelect={(docId) => navigateToDoc(docId)}
            onOpenSettings={() => setSettingsOpen(true)}
            fullPage={full}
          />
        );
      case "downloads":
        return (
          <>
            {full && <PageHeader title="Downloads" />}
            <DownloadsTab currentDocId={hashDocId} onSelect={(docId) => navigateToDoc(docId)} />
          </>
        );
      case "generation":
        return (
          <>
            {full ? <PageHeader title="Generation" /> : <h2 className="sidebar-subheader">Generation</h2>}
            <div className="library-panel">
              <GenerationPanel onOpenSettings={() => setSettingsOpen(true)} />
            </div>
          </>
        );
      default:
        return (
          <>
            {full ? <PageHeader title="Trash" /> : <h2 className="sidebar-subheader">Trash</h2>}
            <div className="library-panel">
              <Trash />
            </div>
          </>
        );
    }
  }

  const tabs: { tab: SidebarTab; label: string; icon: ReactNode }[] = [
    { tab: "library", label: "All books", icon: <IconNavBooks /> },
    { tab: "documents", label: "Uploads", icon: <IconNavUploads /> },
    { tab: "downloads", label: "Downloads", icon: <IconNavDownloads /> },
  ];

  return (
    <PlayerProvider>
    <ShellActionsContext.Provider value={shellActions}>
    <div className={`app${focused ? " app-focus" : ""}${showLibraryPlayer ? " has-library-player" : ""}${collapsed ? " app-sidebar-collapsed" : ""}`} ref={appRef}>
      {fullPage ? (
        <>
          <nav className="nav" aria-label="Main">
            <div className="nav-brand">Kotoba</div>
            <div className="nav-section">Library</div>
            {tabs.map(({ tab, label, icon }) => (
              <NavItem
                key={tab}
                icon={icon}
                label={label}
                action={tab}
                current={sidebarTab === tab}
                onClick={() => selectSidebarTab(tab)}
              />
            ))}
            <div className="nav-section">Other</div>
            <NavItem icon={<IconNavSettings />} label="Settings" action="settings" onClick={() => setSettingsOpen(true)} />
            {phoneAvailable && (
              <NavItem icon={<IconNavPhone />} label="Phone" action="phone" onClick={() => setPhoneOpen(true)} />
            )}
            <NavItem
              icon={<IconNavTrash />}
              label="Trash"
              action="trash"
              current={sidebarTab === "trash"}
              onClick={openTrash}
            />
          </nav>
          <section className="library-view">
            <BannerContext.Provider value={<StatusBanner engines={engines} activeEngineId={activeEngineId} />}>
              {tabContent(true)}
            </BannerContext.Provider>
          </section>
        </>
      ) : (
      <aside
        className={`sidebar${hideSidebar ? " sidebar-hidden" : ""}`}
        ref={sidebarRef}
        aria-hidden={hideSidebar || undefined}
        inert={hideSidebar || undefined}
        style={
          hideSidebar
            ? { flex: "0 0 0px", minWidth: 0 }
            : { flex: `0 1 ${sidebarWidth}px`, minWidth: 0 }
        }
      >
        <div className="sidebar-inner" style={{ "--sidebar-w": `${sidebarWidth}px` } as CSSProperties}>
        <div className="sidebar-header">
          <div className="sidebar-header-row">
            <h1>Kotoba</h1>
            <div className="sidebar-header-actions">
              <button
                type="button"
                className="settings-trigger"
                aria-label="Settings"
                title="Settings"
                data-action="settings"
                onClick={() => setSettingsOpen(true)}
              >
                <IconNavSettings />
              </button>
              {phoneAvailable && (
                <button
                  type="button"
                  className="settings-trigger"
                  aria-label="Phone"
                  title="Phone"
                  data-action="phone"
                  onClick={() => setPhoneOpen(true)}
                >
                  <IconNavPhone />
                </button>
              )}
              <button
                type="button"
                className="settings-trigger"
                aria-label="Trash"
                title="Trash"
                data-action="trash"
                aria-pressed={sidebarTab === "trash"}
                onClick={openTrash}
              >
                <IconNavTrash />
              </button>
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
            </div>
          </div>
        </div>
        <StatusBanner engines={engines} activeEngineId={activeEngineId} />

        <nav className="sidebar-nav" aria-label="Library">
          {tabs.map(({ tab, label, icon }) => (
            <NavItem
              key={tab}
              icon={icon}
              label={label}
              action={tab}
              current={sidebarTab === tab}
              onClick={() => selectSidebarTab(tab)}
            />
          ))}
        </nav>

        {tabContent(false)}
        </div>
      </aside>
      )}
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
              {focusMode ? <IconCollapse /> : <IconExpand />}
            </button>
            <button
              type="button"
              className="reader-close-button"
              aria-label="Close document"
              title="Close document"
              onClick={closeDocumentView}
            >
              <IconClose />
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
    </ShellActionsContext.Provider>
    </PlayerProvider>
  );
}
