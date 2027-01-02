import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { eventsBack, useReaderStore } from "./store/reader";
import { useModelsStore } from "./store/models";
import { useAudioStore } from "./store/audio";
import { docEventsUrl, globalEventsUrl, subscribeToEvents } from "./api/sse";
import type {
  ModelsChangedEvent,
  SettingsChangedEvent,
  CoverReadyEvent,
  DocPreviewEvent,
  Document,
  DocLearningEvent,
  DocPositionEvent,
  EngineStatusEvent,
  ExtractDoneEvent,
  ExtractFailedEvent,
  ExtractProgressEvent,
  ExtractReadableEvent,
  RecordingChangedEvent,
  GenerationQueueEvent,
} from "./api/types";
import { BannerContext, BannerSlot } from "./components/bannerSlot";
import { GpuBanner } from "./components/GpuBanner";
import { SetupNotice } from "./components/SetupNotice";
import { useFirstStart } from "./lib/useFirstStart";
import { followSetup } from "./store/setup";
import { StatusBanner } from "./components/StatusBanner";
import { Upload } from "./components/Upload";
import { Library } from "./components/Library";
import { LibraryTab } from "./components/LibraryTab";
import {
  IconMenu,
  IconNavBooks,
  IconNavQueue,
  IconNavPhone,
  IconNavSettings,
  IconNavTrash,
  IconNavWords,
  IconNavDisk,
  IconNavUploads,
  IconTranslation,
  IconSidebar,
  KotobaMark,
} from "./ui/icons";
import { ShellActionsContext } from "./shellActions";
import { Reader } from "./components/Reader";
import { coalesce } from "./lib/coalesce";
import { later } from "./lib/later";
import { loadListenMode, storeListenMode, type ListenMode } from "./lib/listenMode";
import { PlayerBar } from "./components/PlayerBar";
import { PlayerProvider, usePlayer } from "./player/PlayerContext";
import { UpdateToast } from "./components/UpdateToast";
import { UPDATES_GROUP_ID, useAvailableUpdate } from "./components/useAvailableUpdate";
import { Toast } from "./components/Toast";
import { NextBookToast } from "./components/NextBookToast";
import { NowPlayingBar, useNowPlaying } from "./components/NowPlayingBar";
import { activeDevice, showPhoneBar, useConnectStore } from "./connect/connectStore";
import { isActivePlaybackState } from "./player/playerRuntime";
import { attachLibrarySpace } from "./player/keyboardShortcuts";
import { phoneBridge } from "./lib/desktop";
import { useOpenedFiles } from "./lib/useOpenedFiles";
import { storeShelves } from "./lib/collections";
import { useReadNextSync } from "./lib/useReadNextSync";
import { useReadNextStore } from "./store/readNext";
import { isAudioFile } from "./lib/recording";
import { useRecordingsStore } from "./store/recordings";
import { useLearningBook } from "./lib/useLearningBook";
import { useHasLearning } from "./lib/useHasLearning";
import { navigateToDoc, parseDocIdFromHash } from "./lib/navigate";
import { loadStoredSidebarTab, storeSidebarTab, type SidebarTab } from "./lib/sidebarTab";
import { useWindowDrop } from "./ui/hooks/useWindowDrop";
import { addAndOpen, addBooks } from "./store/uploads";
import "./settings.css";
import "./bookmarks.css";
import { Button, IconButton, NavItem, PageHeader, RowButton, SearchField } from "./ui";

// Not on screen when the window opens, or only rarely.
const QueueTab = later(() => import("./components/QueueTab").then((m) => m.QueueTab));
const WordsTab = later(() => import("./components/WordsTab").then((m) => m.WordsTab));
const OnDiskTab = later(() => import("./components/OnDiskTab").then((m) => m.OnDiskTab));
const Trash = later(() => import("./components/Trash").then((m) => m.Trash));
const SettingsDialog = later(() => import("./components/SettingsDialog").then((m) => m.SettingsDialog));
const PhonePanel = later(() => import("./components/PhonePanel").then((m) => m.PhonePanel));
const SetupDialog = later(() => import("./components/SetupDialog").then((m) => m.SetupDialog));

const PARTIAL_TEXT_POLL_MS = 10_000;

/** The full player bar, docked at the bottom of the window (library and
 * reader alike) while a book is loaded (the `PlayerProvider` sits above both views). Publishes its
 * measured height as `--library-player-h` so the library grid can pad for it. */
function LibraryPlayer({ docId, inReader, showRecenter }: { docId: string; inReader: boolean; showRecenter: boolean }) {
  const player = usePlayer();
  const ref = useRef<HTMLDivElement>(null);
  // Space plays/pauses from the library too (the reader has its own, fuller
  // set of shortcuts, `KeyboardShortcuts`).
  const toggleRef = useRef(player.toggle);
  toggleRef.current = player.toggle;
  const spaceEnabled = !inReader && player.isReady;
  useEffect(() => {
    if (!spaceEnabled) return;
    return attachLibrarySpace(document, () => toggleRef.current());
  }, [spaceEnabled]);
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
      {inReader ? (
        <PlayerBar showRecenter={showRecenter} />
      ) : (
        <PlayerBar
          showRecenter={false}
          onOpenReader={() => {
            player.recenter();
            navigateToDoc(docId);
          }}
        />
      )}
    </div>
  );
}

/** The "playing on your phone" strip, docked above the player bar (or at the
 * bottom when no book is loaded here). Publishes its height as
 * `--phone-bar-h` so the layout pads for it. */
function PhoneNowPlaying({ compact }: { compact: boolean }) {
  const received = useNowPlaying();
  const player = usePlayer();
  const desktopPlaying = useAudioStore((s) => isActivePlaybackState(s.playbackState));
  const desktopLoaded = useReaderStore((s) => s.currentDoc !== null);
  const phonePlaying = !!received && received.state.playing;
  const phonePlayedAt = useConnectStore((s) => s.phonePlayedAt);
  const desktopPlayedAt = useConnectStore((s) => s.desktopPlayedAt);
  const devices = { desktopPlaying, phonePlaying, desktopLoaded, desktopPlayedAt, phonePlayedAt };
  const ref = useRef<HTMLDivElement>(null);
  const shown = received !== null && showPhoneBar(devices);
  useEffect(() => {
    const el = ref.current;
    if (!el || !shown) return;
    const root = document.documentElement;
    const publish = () => root.style.setProperty("--phone-bar-h", `${el.offsetHeight}px`);
    publish();
    root.classList.add("phone-bar-on");
    const cleanup = () => {
      root.classList.remove("phone-bar-on");
      root.style.removeProperty("--phone-bar-h");
    };
    if (typeof ResizeObserver === "undefined") return cleanup;
    const ro = new ResizeObserver(publish);
    ro.observe(el);
    return () => {
      ro.disconnect();
      cleanup();
    };
  }, [shown]);
  if (!received || !shown) return null;
  return (
    <div className="now-playing-dock" ref={ref}>
      <NowPlayingBar
        received={received}
        compact={compact}
        onOpen={navigateToDoc}
        onPlayHere={() => player.transferHere()}
        onPickPhone={() => player.transferToPhone()}
        current={activeDevice(devices)}
      />
    </div>
  );
}

/** One row of the nav: icon + label (+ a count); `aria-current` marks the page. */
function SideNavItem({
  icon,
  label,
  current = false,
  onClick,
  action,
  badge,
}: {
  icon: ReactNode;
  label: string;
  current?: boolean;
  /** Quiet count on the right (e.g. books being prepared or waiting). */
  badge?: { count: number; label: string };
  onClick: () => void;
  action: string;
}) {
  return (
    <NavItem
      className="nav-item"
      icon={icon}
      selected={current}
      aria-label={badge && badge.count > 0 ? `${label}, ${badge.label}` : undefined}
      badge={badge?.count}
      badgeClassName="nav-badge"
      data-action={action}
      onClick={onClick}
    >
      <span className="nav-label">{label}</span>
    </NavItem>
  );
}

/** A tab's header, with the engine notices under it. */
function TabHeader({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <>
    <PageHeader title={title}>{children}</PageHeader>
    <BannerSlot />
    </>
  );
}

export default function App() {
  const [hashDocId, setHashDocId] = useState(() => parseDocIdFromHash(window.location.hash));
  useEffect(followSetup, []);
  useFirstStart();
  const [settingsOpen, setSettingsOpen] = useState(false);
  const availableUpdate = useAvailableUpdate();
  const [settingsTarget, setSettingsTarget] = useState<{ category: "performance" | "general" | "library"; scrollTo?: string } | null>(null);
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
      openQueue: () => {
        window.location.hash = "";
        setHashDocId(null);
        setSidebarTab("queue");
      },
    }),
    [],
  );

  const [listenMode, setListenModeState] = useState<ListenMode>(loadListenMode);
  function setListenMode(mode: ListenMode): void {
    setListenModeState(mode);
    storeListenMode(mode);
  }

  const loadLibrary = useReaderStore((s) => s.loadLibrary);
  const loadSettings = useReaderStore((s) => s.loadSettings);
  const ensureOpen = useReaderStore((s) => s.ensureOpen);
  const onExtractProgress = useReaderStore((s) => s.onExtractProgress);
  const onExtractDone = useReaderStore((s) => s.onExtractDone);
  const onExtractFailed = useReaderStore((s) => s.onExtractFailed);
  const onLibraryExtractProgress = useReaderStore((s) => s.onLibraryExtractProgress);
  const onLibraryExtractDone = useReaderStore((s) => s.onLibraryExtractDone);
  const onExtractReadable = useReaderStore((s) => s.onExtractReadable);
  const completeText = useReaderStore((s) => s.completeText);
  const textPartial = useReaderStore((s) => s.textPartial);
  const onLibraryExtractFailed = useReaderStore((s) => s.onLibraryExtractFailed);
  const onCoverReady = useReaderStore((s) => s.onCoverReady);
  const onDocPreview = useReaderStore((s) => s.onDocPreview);
  const onDocLearning = useReaderStore((s) => s.onDocLearning);
  const onDocPosition = useReaderStore((s) => s.onDocPosition);
  const loadEngines = useReaderStore((s) => s.loadEngines);
  const applyEngineStatus = useReaderStore((s) => s.applyEngineStatus);
  const engines = useReaderStore((s) => s.engines);
  const refreshGeneration = useReaderStore((s) => s.refreshGeneration);
  const queueCount = useReaderStore((s) => s.generation?.items.filter((i) => i.state !== "failed").length ?? 0);
  const applyGenerationState = useReaderStore((s) => s.applyGenerationState);
  const currentDocId = useReaderStore((s) => s.currentDocId);
  const loadedDocIdRef = useRef(currentDocId);
  loadedDocIdRef.current = currentDocId;
  const focusMode = useReaderStore((s) => s.focusMode);
  const sidebarCollapsed = useReaderStore((s) => s.sidebarCollapsed);
  const setSidebarCollapsed = useReaderStore((s) => s.setSidebarCollapsed);
  const activeEngineId = useReaderStore((s) => s.currentDoc?.engine_id ?? null);
  // "Moved to the Trash on another device" and the like (#264).
  useReadNextSync();
  const notice = useReaderStore((s) => s.notice);
  const noticeToast = useMemo(() => (notice ? { text: notice } : null), [notice]);
  const closeNotice = useCallback(() => useReaderStore.getState().setNotice(null), []);

  useEffect(() => {
    void loadLibrary();
    void loadEngines();
    void useModelsStore.getState().load();
    void useRecordingsStore.getState().load().catch(() => {});
    // Seeds the library cards' "Preparing" rings before the user ever
    // opens the Queue.
    void refreshGeneration();
  }, [loadLibrary, loadEngines, refreshGeneration]);

  // Books dropped anywhere in the window but the Uploads drop area: the
  // library page takes them (#219), as it does with "Add book…". Dropped on
  // the page itself they go where it is: a collection, or the language books.
  const [dropped, setDropped] = useState<File[] | null>(null);
  useWindowDrop((files) => {
    setSettingsOpen(false);
    setPhoneOpen(false);
    if (sidebarTab === "documents" && !hashDocId && !files.some(isAudioFile)) return void addAndOpen(files, navigateToDoc);
    // On the words: a book to learn with, added where those are.
    if (sidebarTab === "words" && !hashDocId) selectSidebarTab("learning");
    else if ((sidebarTab !== "library" && sidebarTab !== "learning") || hashDocId) {
      storeShelves([]);
      closeDocumentView();
      selectSidebarTab("library");
    }
    setDropped(files);
  });

  // "Open with > Kotoba" in the file manager (desktop app).
  useOpenedFiles({
    onLibraryChanged: () => void loadLibrary(),
    onOpen: (docId) => {
      setSettingsOpen(false);
      setPhoneOpen(false);
      navigateToDoc(docId);
    },
  });

  // Hash-based routing (`#/doc/<id>`) — no router library, per the plan.
  useEffect(() => {
    function onHashChange() {
      const docId = parseDocIdFromHash(window.location.hash);
      // Asked for before the reader is drawn, not after.
      if (docId) void ensureOpen(docId);
      setHashDocId(docId);
    }
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, [ensureOpen]);

  // The hash says which book is VISIBLE in the reader; the store's
  // `currentDocId` says which is LOADED (and playing). Leaving the reader
  // (empty hash) keeps the book loaded for the mini player; opening a
  // different one replaces it; re-opening the loaded one is a no-op.
  useEffect(() => {
    if (!hashDocId) return;
    void ensureOpen(hashDocId);
  }, [hashDocId, ensureOpen]);

  // Global SSE: one `engine.status` event per engine (see the pinned M3
  // contract) — merged into the `engines` list seeded from `GET
  // /api/engines`. The PlayerBar's engine/voice selector and StatusBanner
  // both read from this.
  useEffect(() => {
    const booksChanged = coalesce(loadLibrary);
    const sub = subscribeToEvents(globalEventsUrl(), {
      "engine.status": (evt: EngineStatusEvent) => applyEngineStatus(evt),
      // Voice models (ADR 0038): the payload is the whole list.
      "models.changed": (evt: ModelsChangedEvent) => useModelsStore.getState().apply(evt.models),
      // Settings written anywhere (another window, the phone, an api client),
      // so e.g. a library folder set elsewhere shows without a reload. Any
      // other reason moved every document's start: refetch those too.
      "settings.changed": (evt: SettingsChangedEvent) => {
        if (evt.reason === "books") return booksChanged();
        void loadSettings();
        if (evt.reason !== "settings") void loadLibrary();
      },
      // The payload IS the full `GenerationState` (see `routers/
      // generation.py`), so this is a plain replace, same as
      // `applyEngineStatus` above -- no follow-up GET. Keeps the library cards'
      // rings (and, while it's open, the Queue) live the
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
      "extract.readable": (data: ExtractReadableEvent) => void onExtractReadable(data.doc_id),
      "extract.done": (data: ExtractDoneEvent) => void onLibraryExtractDone(data.doc_id),
      "extract.failed": (data: ExtractFailedEvent) => onLibraryExtractFailed(data.doc_id, data.error),
      // The cover thumbnail lands on disk sometime AFTER `extract.done`
      // (its own step, past the point `onLibraryExtractDone`'s refetch
      // already ran) -- only published when a cover was actually written,
      // so there's no "missing cover" case to also handle here.
      "read_next.changed": () => void useReadNextStore.getState().load(),
      // Listened to its end: that can take a book off Read next.
      "stats.changed": () => void useReadNextStore.getState().load(),
      "library.placed": () => void loadLibrary(),
      "library.not_placed": (data: { title: string }) =>
        useReaderStore.getState().setNotice(`“${data.title}” couldn't be put in your library folder. It stays in Uploads; Kotoba tries again later.`),
      "recording.changed": (data: RecordingChangedEvent) => void useRecordingsStore.getState().onChanged(data).catch(() => {}),
      "cover.ready": (data: CoverReadyEvent) => onCoverReady(data.doc_id),
      "doc.preview": (data: DocPreviewEvent) => void onDocPreview(data.doc_id),
      "doc.learning": (data: DocLearningEvent) => onDocLearning(data),
      // Another client moved a reading position: patch the library card.
      "doc.position": (data: DocPositionEvent) => onDocPosition(data),
    }, undefined, () => {
      eventsBack();
      void useRecordingsStore.getState().eventsBack().catch(() => {});
    });
    return () => sub.close();
  }, [
    applyEngineStatus,
    applyGenerationState,
    onLibraryExtractProgress,
    onLibraryExtractDone,
    onExtractReadable,
    onLibraryExtractFailed,
    onCoverReady,
    onDocPreview,
    onDocLearning,
    onDocPosition,
    loadSettings,
    loadLibrary,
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

  // `extract.done` brings the rest of a book that was opened early. Should
  // that event get lost (a dropped connection), playback would wait at the
  // end of the first chapters forever: look for it now and then too.
  useEffect(() => {
    if (!currentDocId || !textPartial) return;
    const timer = setInterval(() => void completeText(currentDocId).catch(() => {}), PARTIAL_TEXT_POLL_MS);
    return () => clearInterval(timer);
  }, [currentDocId, textPartial, completeText]);

  // No document open: the library page. Otherwise the reader sits in the
  // same shell (nav + main + docked player).
  const fullPage = !hashDocId;
  const showLibraryPlayer = !!currentDocId;
  // Focus mode (`f` / the expand button, see store.focusMode): with a document
  // open, drop the nav entirely so <main> is the whole page. Reader.tsx hides
  // the chapter list for the same flag.
  const focused = !fullPage && focusMode;
  // The nav alone hidden (`b` / the header button), chapter list kept.
  // Never applies on the library page, or the nav would be unreachable.
  const collapsed = !fullPage && !focused && sidebarCollapsed;
  const hideNav = focused || collapsed;

  const uploadsFilter = (d: Document) =>
    d.library_book_id == null &&
    !d.ephemeral &&
    (!uploadsQuery.trim() || d.title.toLowerCase().includes(uploadsQuery.trim().toLowerCase()));

  useLearningBook();
  const hasLearning = useHasLearning();
  const libraryLoaded = useReaderStore((s) => s.libraryLoaded);
  const libraryFailed = useReaderStore((s) => s.libraryFailed);
  const uploadsEmpty = !libraryLoaded
    ? "Loading…"
    : libraryFailed
      ? "Couldn't load your books."
      : uploadsQuery.trim()
        ? "No books match your search."
        : "No uploads. Books that aren't in your library folder show up here.";
  const phoneAvailable = phoneBridge() != null;

  /** The body of whichever tab is selected (the library page). */
  function tabContent(): ReactNode {
    switch (sidebarTab) {
      case "documents":
        return (
          <>
            <TabHeader title="Uploads">
              <SearchField className="library-tab-search" value={uploadsQuery} onChange={setUploadsQuery} label="Search uploads" />
            </TabHeader>
            <div className="library-panel">
              <Upload onUploaded={(docId) => navigateToDoc(docId)} />
              <Library
                currentDocId={hashDocId}
                onSelect={(docId) => navigateToDoc(docId)}
                filter={uploadsFilter}
                emptyMessage={uploadsEmpty}
                emptyAction={libraryFailed ? <Button onClick={() => void loadLibrary()}>Try again</Button> : undefined}
                uploads
              />
            </div>
          </>
        );
      case "library":
        return (
          <LibraryTab
            currentDocId={hashDocId}
            onSelect={(docId) => navigateToDoc(docId)}
            onOpenSettings={() => {
              setSettingsTarget({ category: "library" });
              setSettingsOpen(true);
            }}
            fullPage
            dropped={dropped}
            onDropped={() => setDropped(null)}
            onAdd={addBooks}
          />
        );
      case "queue":
        return (
          <QueueTab
              header={(tools) => <TabHeader title="Queue">{tools}</TabHeader>}
              currentDocId={hashDocId}
              onSelect={(docId) => navigateToDoc(docId)}
              onChooseBooks={() => selectSidebarTab("library")}
              onOpenQueueSettings={() => {
                setSettingsTarget({ category: "performance", scrollTo: "settings-preparing-books" });
                setSettingsOpen(true);
              }}
            />
        );
      case "learning":
        return (
          <LibraryTab
            key="learning"
            learning
            fullPage
            currentDocId={hashDocId}
            onSelect={navigateToDoc}
            dropped={dropped}
            onDropped={() => setDropped(null)}
          />
        );
      case "words":
        return <WordsTab header={(tools) => <TabHeader title="Words">{tools}</TabHeader>} onOpenBook={navigateToDoc} />;
      case "disk":
        return (
          <OnDiskTab
            header={(tools) => <TabHeader title="Storage">{tools}</TabHeader>}
            currentDocId={hashDocId}
            onSelect={(docId) => navigateToDoc(docId)}
          />
        );
      default:
        return (
          <>
            <TabHeader title="Trash" />
            <div className="library-panel">
              <Trash />
            </div>
          </>
        );
    }
  }

  const tabs: { tab: SidebarTab; label: string; icon: ReactNode }[] = [
    { tab: "library", label: "All books", icon: <IconNavBooks /> },
    // Always there, also when empty: a page that goes away with its last book
    // looks like something broke.
    { tab: "documents", label: "Uploads", icon: <IconNavUploads /> },
    { tab: "queue", label: "Queue", icon: <IconNavQueue /> },
    { tab: "disk", label: "Storage", icon: <IconNavDisk /> },
  ];

  // Nothing of learning shows for someone who only listens.
  const showLanguages = hasLearning || sidebarTab === "learning" || sidebarTab === "words";
  const languageTabs: typeof tabs = [
    { tab: "learning", label: "Books", icon: <IconTranslation /> },
    { tab: "words", label: "Words", icon: <IconNavWords /> },
  ];
  const navItem = ({ tab, label, icon }: (typeof tabs)[number]) => (
    <SideNavItem
      key={tab}
      icon={icon}
      label={label}
      action={tab}
      current={fullPage && sidebarTab === tab}
      badge={
        tab === "queue"
          ? { count: queueCount, label: `${queueCount} ${queueCount === 1 ? "book" : "books"}` }
          : undefined
      }
      onClick={() => goToTab(tab)}
    />
  );

  // Picking a library page from beside an open book leaves the reader.
  function goToTab(tab: SidebarTab): void {
    selectSidebarTab(tab);
    if (hashDocId) closeDocumentView();
  }

  // Other components (the library's toast "View" button) ask to switch pages.
  const goToTabRef = useRef(goToTab);
  goToTabRef.current = goToTab;
  useEffect(() => {
    const known: SidebarTab[] = ["documents", "library", "queue", "disk", "learning", "words", "trash"];
    const onGoto = (e: Event) => {
      const detail = (e as CustomEvent).detail as string;
      // "downloads" is the old name of the queue tab.
      const tab = (detail === "downloads" ? "queue" : detail) as SidebarTab;
      if (known.includes(tab)) goToTabRef.current(tab);
    };
    window.addEventListener("kotoba:goto-tab", onGoto);
    return () => window.removeEventListener("kotoba:goto-tab", onGoto);
  }, []);

  const banner = (
    <>
      {fullPage && <SetupNotice />}
      <StatusBanner engines={engines} activeEngineId={activeEngineId} />
      {fullPage && (
        <GpuBanner
          onSettings={() => {
            setSettingsTarget({ category: "performance", scrollTo: "settings-compute-device" });
            setSettingsOpen(true);
          }}
        />
      )}
    </>
  );

  return (
    <PlayerProvider>
    <ShellActionsContext.Provider value={shellActions}>
    <div className={`app${focused ? " app-focus" : ""}${showLibraryPlayer ? " has-library-player" : ""}${collapsed ? " app-sidebar-collapsed" : ""}`}>
      <nav
        className={`nav${hideNav ? " nav-hidden" : ""}`}
        aria-label="Main"
        aria-hidden={hideNav || undefined}
        inert={hideNav || undefined}
      >
        <div className="nav-brand">
          <RowButton className="nav-brand-home" aria-label="Kotoba, all books" title="All books" onClick={() => goToTab("library")}>
            <KotobaMark />
            Kotoba
          </RowButton>
          {!fullPage && (
            <IconButton
              className="nav-hide-button"
              label="Hide sidebar"
              title="Hide sidebar (Shift+B)"
              aria-expanded={true}
              onClick={() => setSidebarCollapsed(true)}
            >
              <IconSidebar />
            </IconButton>
          )}
        </div>
        <div className="nav-section">Library</div>
        {tabs.map(navItem)}
        {showLanguages && (
          <>
            <div className="nav-section">Languages</div>
            {languageTabs.map(navItem)}
          </>
        )}
        <div className="nav-section">Other</div>
        <SideNavItem
          icon={<IconNavSettings />}
          label="Settings"
          action="settings"
          badge={availableUpdate ? { count: 1, label: `Kotoba ${availableUpdate} is available` } : undefined}
          onClick={() => setSettingsOpen(true)}
        />
        {phoneAvailable && (
          <SideNavItem icon={<IconNavPhone />} label="Phone" action="phone" onClick={() => setPhoneOpen(true)} />
        )}
        <SideNavItem
          icon={<IconNavTrash />}
          label="Trash"
          action="trash"
          current={fullPage && sidebarTab === "trash"}
          onClick={() => goToTab("trash")}
        />
      </nav>
      <BannerContext.Provider value={banner}>
        {fullPage ? (
          <section className="library-view">{tabContent()}</section>
        ) : (
          <main className="main">
            <Reader
              listenMode={listenMode}
              onListenModeChange={setListenMode}
              onClose={closeDocumentView}
              navToggle={
                collapsed ? (
                  <IconButton
                    className="reader-icon-button sidebar-hamburger"
                    label="Show sidebar"
                    title="Show sidebar (Shift+B)"
                    aria-expanded={false}
                    onClick={() => setSidebarCollapsed(false)}
                  >
                    <IconMenu />
                  </IconButton>
                ) : undefined
              }
            />
          </main>
        )}
      </BannerContext.Provider>
      {showLibraryPlayer && currentDocId && (
        <LibraryPlayer docId={currentDocId} inReader={!fullPage} showRecenter={listenMode === "read"} />
      )}
      <PhoneNowPlaying compact={showLibraryPlayer} />
      {settingsOpen && (
        <SettingsDialog
          initialCategory={settingsTarget?.category}
          scrollTo={settingsTarget?.scrollTo}
          onClose={() => {
            setSettingsOpen(false);
            setSettingsTarget(null);
          }}
          onOpenBook={(docId) => {
            setSettingsOpen(false);
            navigateToDoc(docId);
          }}
        />
      )}
      {phoneOpen && <PhonePanel onClose={() => setPhoneOpen(false)} />}
      <SetupDialog />
      <NextBookToast />
      <Toast toast={noticeToast} onClose={closeNotice} />
      <UpdateToast
        onView={() => {
          setSettingsTarget({ category: "general", scrollTo: UPDATES_GROUP_ID });
          setSettingsOpen(true);
        }}
      />
    </div>
    </ShellActionsContext.Provider>
    </PlayerProvider>
  );
}
