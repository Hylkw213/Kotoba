/**
 * Top-level phone shell -- the mobile counterpart to `src/App.tsx`.
 * Owns everything a standalone shell has to own for itself (see the M7
 * plan's "What the mobile shell must respect", couplings #2, #4, #5):
 *
 *  - service-worker registration, the "new version" prompt and
 *    `navigator.storage.persist()` reporting (M7.1's `shell/
 *    placeholder.tsx` did this; this file replaces it),
 *  - an install affordance + an escape hatch back to the desktop shell
 *    (the gap called out in this unit's brief: `entry.ts` only injects
 *    the PWA manifest on the "mobile" decision, so without a mounted
 *    shell offering install there is nowhere for that manifest to
 *    matter),
 *  - `#/doc/<id>` hash routing (same scheme as `App.tsx`, so existing
 *    links keep working -- see the plan's "must respect" #5),
 *  - two of the three SSE subscriptions the plan calls out (#4): global
 *    `engine.status` and the per-doc `extract.*` trio. The third
 *    (`chunk.ready`) is `MobileReader`'s, exactly like `App.tsx` vs.
 *    `Reader.tsx` split it on desktop.
 *
 * Renders exactly one of `MobileLibrary` / `MobileReader` at a time --
 * never both, and `MobileReader` is the only place `PlayerProvider`
 * mounts (coupling #2: two concurrent `PlayerProvider`s would fight over
 * the audio engine).
 */

import { useEffect, useRef, useState } from "react";
import { useReaderStore } from "../../src/store/reader";
import { useAudioStore } from "../../src/store/audio";
import { docEventsUrl, globalEventsUrl, subscribeToEvents } from "../../src/api/sse";
import type {
  EngineStatusEvent,
  ExtractDoneEvent,
  ExtractFailedEvent,
  ExtractProgressEvent,
} from "../../src/api/types";
import { MOBILE_SHELL_STORAGE_KEY, type ShellChoice } from "../offline/protocol";
import { applyUpdate, registerServiceWorker, type RegisterResult } from "../offline/register";
import { MobileLibrary } from "./MobileLibrary";
import { MobileReader } from "./MobileReader";
import { DownloadButton } from "./DownloadButton";
import { Preflight } from "./Preflight";

function parseDocIdFromHash(hash: string): string | null {
  const m = hash.match(/^#\/doc\/([^/]+)$/);
  return m ? decodeURIComponent(m[1]) : null;
}

function navigateToDoc(docId: string): void {
  window.location.hash = `#/doc/${encodeURIComponent(docId)}`;
}

/** Same try/catch-swallow write as `main-mobile.tsx`'s `persistShellChoice`
 * -- duplicated rather than shared for the same reason `shell/
 * placeholder.tsx` used to duplicate it: this is the ONE explicit,
 * permanent "no" (case 2 of `entry.ts`'s selection order), distinct from
 * `main-mobile.tsx`'s offer banner, which dismisses without persisting
 * anything. */
function persistShellChoice(choice: ShellChoice): void {
  try {
    window.localStorage.setItem(MOBILE_SHELL_STORAGE_KEY, choice);
  } catch {
    // ignore -- see the comment above
  }
}

/** Chrome's `beforeinstallprompt` event isn't in lib.dom.d.ts. Minimal
 * shape for the two members actually used below. */
interface BeforeInstallPromptEvent extends Event {
  prompt: () => Promise<void>;
  userChoice: Promise<{ outcome: "accepted" | "dismissed" }>;
}

export function MobileApp() {
  const [hashDocId, setHashDocId] = useState(() => parseDocIdFromHash(window.location.hash));
  const [menuOpen, setMenuOpen] = useState(false);
  const [preflightOpen, setPreflightOpen] = useState(false);
  const menuRef = useRef<HTMLDivElement | null>(null);

  const loadLibrary = useReaderStore((s) => s.loadLibrary);
  const loadEngines = useReaderStore((s) => s.loadEngines);
  const openDocument = useReaderStore((s) => s.openDocument);
  const closeDocument = useReaderStore((s) => s.closeDocument);
  const onExtractProgress = useReaderStore((s) => s.onExtractProgress);
  const onExtractDone = useReaderStore((s) => s.onExtractDone);
  const onExtractFailed = useReaderStore((s) => s.onExtractFailed);
  const applyEngineStatus = useReaderStore((s) => s.applyEngineStatus);
  const currentDocId = useReaderStore((s) => s.currentDocId);
  // For `DownloadButton`, which needs the whole Document (engine/voice/speed
  // triple + chunk count), not just its id.
  const currentDoc = useReaderStore((s) => s.currentDoc);

  useEffect(() => {
    void loadLibrary();
    void loadEngines();
  }, [loadLibrary, loadEngines]);

  // Hash-based routing -- identical scheme to `App.tsx`'s, so an existing
  // `#/doc/<id>` link (bookmarked, or shared from the desktop app) opens
  // the same book here.
  useEffect(() => {
    function onHashChange(): void {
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

  // SSE #1/#3 (of the plan's three): global engine.status, and per-doc
  // extraction progress -- see the file comment. Mirrors App.tsx:129-147
  // verbatim; `MobileReader` owns the third (chunk.ready), mirroring
  // Reader.tsx:186-200.
  useEffect(() => {
    const sub = subscribeToEvents(globalEventsUrl(), {
      "engine.status": (evt: EngineStatusEvent) => applyEngineStatus(evt),
    });
    return () => sub.close();
  }, [applyEngineStatus]);

  useEffect(() => {
    if (!currentDocId) return;
    const docId = currentDocId;
    const sub = subscribeToEvents(docEventsUrl(docId), {
      "extract.progress": (data: ExtractProgressEvent) => onExtractProgress(docId, data.stage, data.pct),
      "extract.done": (_data: ExtractDoneEvent) => void onExtractDone(docId),
      "extract.failed": (data: ExtractFailedEvent) => onExtractFailed(docId, data.error),
    });
    return () => sub.close();
  }, [currentDocId, onExtractProgress, onExtractDone, onExtractFailed]);

  // ---- SW registration, update prompt, storage persistence ----
  const [registerResult, setRegisterResult] = useState<RegisterResult | null>(null);
  const [registerError, setRegisterError] = useState<string | null>(null);
  const [updateAvailable, setUpdateAvailable] = useState(false);

  useEffect(() => {
    registerServiceWorker({
      onUpdateAvailable: () => setUpdateAvailable(true),
      // Defer the auto-reload (see `offline/register.ts`) while audio is
      // actually engaged -- "playing" | "buffering" | "seeking" |
      // "loading" is the SAME set `PlayerContext.tsx`'s own
      // `isActivePlaybackState` treats as "the user is listening right
      // now" (it drives `toggle()`'s play/pause decision there); mirrored
      // here rather than imported because it's a local, unexported
      // helper, and duplicating four literal state names is cheaper than
      // widening that file's exports for one caller. "paused"/"idle"/
      // "ready"/"ended" are deliberately NOT included -- nothing audible
      // is happening in any of those, so a reload can't interrupt it.
      shouldDeferReload: () => {
        const s = useAudioStore.getState().playbackState;
        return s === "playing" || s === "buffering" || s === "seeking" || s === "loading";
      },
    })
      .then(setRegisterResult)
      .catch((err: unknown) => setRegisterError(err instanceof Error ? err.message : String(err)));
  }, []);

  // ---- install affordance ----
  // Chrome fires `beforeinstallprompt` once install criteria are met
  // (manifest present -- see `entry.ts`'s `ensureManifestLink` -- plus a
  // controlling SW, both of which are only true on the "mobile" path).
  // Captured (and its default prevented, so Chrome doesn't show its own
  // mini-infobar at a time we don't control) so a deliberate "Install"
  // button can trigger it instead. If it never fires -- already
  // installed, criteria not yet met, or a Chrome build that doesn't
  // support it -- `menuOpen`'s hint text below is the fallback, so
  // installability is never silently undiscoverable.
  const [installPrompt, setInstallPrompt] = useState<BeforeInstallPromptEvent | null>(null);
  const [standalone] = useState(() => window.matchMedia("(display-mode: standalone)").matches);

  useEffect(() => {
    function onBeforeInstallPrompt(e: Event): void {
      e.preventDefault();
      setInstallPrompt(e as BeforeInstallPromptEvent);
    }
    window.addEventListener("beforeinstallprompt", onBeforeInstallPrompt);
    return () => window.removeEventListener("beforeinstallprompt", onBeforeInstallPrompt);
  }, []);

  async function handleInstallClick(): Promise<void> {
    if (!installPrompt) return;
    await installPrompt.prompt();
    await installPrompt.userChoice;
    // A captured prompt can only be used once.
    setInstallPrompt(null);
  }

  function switchToDesktop(): void {
    persistShellChoice("desktop");
    window.location.reload();
  }

  // Sets state directly rather than relying solely on the `hashchange`
  // listener above to notice -- same belt-and-suspenders approach
  // `App.tsx`'s own `closeDocumentView` uses, so the library view appears
  // the instant the close button is tapped rather than waiting a tick for
  // the event to round-trip.
  function closeDocumentView(): void {
    window.location.hash = "";
    setHashDocId(null);
  }

  useEffect(() => {
    if (!menuOpen) return;
    function onPointerDown(e: MouseEvent): void {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) setMenuOpen(false);
    }
    function onKeyDown(e: KeyboardEvent): void {
      if (e.key === "Escape") setMenuOpen(false);
    }
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [menuOpen]);

  return (
    <div className="mobile-app">
      <header className="mobile-app-topbar">
        <span className="mobile-app-topbar-title">Kotoba</span>
        <div className="mobile-app-topbar-actions">
          {updateAvailable && registerResult && (
            <button
              type="button"
              className="mobile-app-topbar-button mobile-app-topbar-update"
              onClick={() => applyUpdate(registerResult.registration)}
            >
              Update
            </button>
          )}
          {installPrompt && !standalone && (
            <button
              type="button"
              className="mobile-app-topbar-button mobile-app-topbar-install"
              onClick={() => void handleInstallClick()}
            >
              Install
            </button>
          )}
          <div className="mobile-app-menu-wrap" ref={menuRef}>
            <button
              type="button"
              className="mobile-app-topbar-button mobile-app-menu-trigger"
              aria-label="More"
              aria-haspopup="true"
              aria-expanded={menuOpen}
              onClick={() => setMenuOpen((o) => !o)}
            >
              &#8942;
            </button>
            {menuOpen && (
              <div className="mobile-app-menu" role="menu">
                {registerError && (
                  <p className="mobile-app-menu-item mobile-app-menu-error" role="alert">
                    Offline setup failed: {registerError}
                  </p>
                )}
                {registerResult && (
                  <p className="mobile-app-menu-item">
                    Offline storage {registerResult.persisted ? "is persisted" : "is NOT persisted"}
                    {!registerResult.persisted && " -- downloaded books may be evicted under storage pressure."}
                  </p>
                )}
                {!standalone && !installPrompt && (
                  <p className="mobile-app-menu-item mobile-app-menu-hint">
                    Tip: use your browser menu -&gt; "Add to Home screen" to install Kotoba for offline use.
                  </p>
                )}
                <button
                  type="button"
                  className="mobile-app-menu-item mobile-app-menu-action"
                  onClick={() => {
                    setMenuOpen(false);
                    setPreflightOpen(true);
                  }}
                >
                  Ready to fly?
                </button>
                <button
                  type="button"
                  className="mobile-app-menu-item mobile-app-menu-action"
                  onClick={switchToDesktop}
                >
                  Switch to desktop view
                </button>
              </div>
            )}
          </div>
        </div>
      </header>

      {/* Per-book offline download. Lives here rather than inside the
          library grid because that grid is `src/components/Library.tsx` --
          core, and off-limits to `mobile/` (see mobile/boundary.test.ts).
          A slim bar under the topbar also gives the progress/verify states
          somewhere to render that a topbar button could not. */}
      {currentDoc && (
        <div className="mobile-app-download-bar">
          <DownloadButton doc={currentDoc} />
        </div>
      )}

      {hashDocId ? (
        <MobileReader onClose={closeDocumentView} />
      ) : (
        <MobileLibrary onSelect={(docId) => navigateToDoc(docId)} />
      )}

      {preflightOpen && <Preflight onClose={() => setPreflightOpen(false)} />}
    </div>
  );
}
