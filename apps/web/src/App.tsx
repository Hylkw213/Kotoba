import { useEffect, useRef, useState } from "react";
import { useReaderStore } from "./store/reader";
import { docEventsUrl, globalEventsUrl, subscribeToEvents } from "./api/sse";
import type {
  EngineStatusEvent,
  ExtractDoneEvent,
  ExtractFailedEvent,
  ExtractProgressEvent,
} from "./api/types";
import { StatusBanner } from "./components/StatusBanner";
import { Upload } from "./components/Upload";
import { Library } from "./components/Library";
import { LibraryTab } from "./components/LibraryTab";
import { Trash } from "./components/Trash";
import { Reader } from "./components/Reader";
import { SettingsDialog } from "./components/SettingsDialog";
import { PanelDivider } from "./components/PanelDivider";
import { SIDEBAR_SIZE, SIDEBAR_WIDTH_KEY, loadStoredWidth, storeWidth } from "./lib/panelResize";
import { loadStoredSidebarTab, storeSidebarTab, type SidebarTab } from "./lib/sidebarTab";
import "./settings.css";

function parseDocIdFromHash(hash: string): string | null {
  const m = hash.match(/^#\/doc\/([^/]+)$/);
  return m ? decodeURIComponent(m[1]) : null;
}

function navigateToDoc(docId: string) {
  window.location.hash = `#/doc/${encodeURIComponent(docId)}`;
}

export default function App() {
  const [hashDocId, setHashDocId] = useState(() => parseDocIdFromHash(window.location.hash));
  const [settingsOpen, setSettingsOpen] = useState(false);
  // "Documents" (upload + the cover-grid of ad-hoc uploads) is the
  // default -- "Library" (the auto-imported contents of the folder
  // configured in Settings) persists across sessions once chosen (see
  // lib/sidebarTab.ts).
  const [sidebarTab, setSidebarTab] = useState<SidebarTab>(() => loadStoredSidebarTab());

  function selectSidebarTab(tab: SidebarTab): void {
    setSidebarTab(tab);
    storeSidebarTab(tab);
  }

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
  const closeDocument = useReaderStore((s) => s.closeDocument);
  const onExtractProgress = useReaderStore((s) => s.onExtractProgress);
  const onExtractDone = useReaderStore((s) => s.onExtractDone);
  const onExtractFailed = useReaderStore((s) => s.onExtractFailed);
  const loadEngines = useReaderStore((s) => s.loadEngines);
  const applyEngineStatus = useReaderStore((s) => s.applyEngineStatus);
  const engines = useReaderStore((s) => s.engines);
  const currentDocId = useReaderStore((s) => s.currentDocId);
  const activeEngineId = useReaderStore((s) => s.currentDoc?.engine_id ?? null);

  useEffect(() => {
    void loadLibrary();
    void loadEngines();
  }, [loadLibrary, loadEngines]);

  // Hash-based routing (`#/doc/<id>`) — no router library, per the plan.
  useEffect(() => {
    function onHashChange() {
      setHashDocId(parseDocIdFromHash(window.location.hash));
    }
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);

  useEffect(() => {
    if (hashDocId) {
      void openDocument(hashDocId);
    } else {
      closeDocument();
    }
  }, [hashDocId, openDocument, closeDocument]);

  // Global SSE: one `engine.status` event per engine (see the pinned M3
  // contract) — merged into the `engines` list seeded from `GET
  // /api/engines`. The PlayerBar's engine/voice selector and StatusBanner
  // both read from this.
  useEffect(() => {
    const sub = subscribeToEvents(globalEventsUrl(), {
      "engine.status": (evt: EngineStatusEvent) => applyEngineStatus(evt),
    });
    return () => sub.close();
  }, [applyEngineStatus]);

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

  return (
    <div className="app" ref={appRef}>
      <aside
        className={`sidebar${fullPage ? " sidebar-full" : ""}`}
        ref={sidebarRef}
        style={fullPage ? { flex: "1 1 auto", minWidth: 0 } : { flex: `0 1 ${sidebarWidth}px`, minWidth: 0 }}
      >
        <div className="sidebar-header">
          <div className="sidebar-header-row">
            <h1>Local Speechify</h1>
            <button
              type="button"
              className="settings-trigger"
              aria-label="Settings"
              title="Settings"
              onClick={() => setSettingsOpen(true)}
            >
              ⚙
            </button>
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
            aria-selected={sidebarTab === "trash"}
            className={`sidebar-tab${sidebarTab === "trash" ? " active" : ""}`}
            onClick={() => selectSidebarTab("trash")}
          >
            Trash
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
        ) : (
          <div className="library-panel">
            <Trash />
          </div>
        )}
      </aside>
      {!fullPage && (
        <>
          <PanelDivider
            panelRef={sidebarRef}
            containerRef={appRef}
            size={SIDEBAR_SIZE}
            onResize={setSidebarWidth}
            onDragEnd={(px) => storeWidth(SIDEBAR_WIDTH_KEY, px)}
          />
          <main className="main">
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
      {settingsOpen && <SettingsDialog onClose={() => setSettingsOpen(false)} />}
    </div>
  );
}
