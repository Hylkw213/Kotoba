import { useEffect, useState } from "react";
import { useReaderStore } from "./store/reader";
import { docEventsUrl, globalEventsUrl, subscribeToEvents } from "./api/sse";
import type {
  EngineStatusEntry,
  ExtractDoneEvent,
  ExtractFailedEvent,
  ExtractProgressEvent,
} from "./api/types";
import { StatusBanner } from "./components/StatusBanner";
import { Upload } from "./components/Upload";
import { Library } from "./components/Library";
import { Reader } from "./components/Reader";

function parseDocIdFromHash(hash: string): string | null {
  const m = hash.match(/^#\/doc\/([^/]+)$/);
  return m ? decodeURIComponent(m[1]) : null;
}

function navigateToDoc(docId: string) {
  window.location.hash = `#/doc/${encodeURIComponent(docId)}`;
}

export default function App() {
  const [hashDocId, setHashDocId] = useState(() => parseDocIdFromHash(window.location.hash));

  const loadLibrary = useReaderStore((s) => s.loadLibrary);
  const openDocument = useReaderStore((s) => s.openDocument);
  const closeDocument = useReaderStore((s) => s.closeDocument);
  const onExtractProgress = useReaderStore((s) => s.onExtractProgress);
  const onExtractDone = useReaderStore((s) => s.onExtractDone);
  const onExtractFailed = useReaderStore((s) => s.onExtractFailed);
  const setEngineStatuses = useReaderStore((s) => s.setEngineStatuses);
  const engineStatuses = useReaderStore((s) => s.engineStatuses);
  const currentDocId = useReaderStore((s) => s.currentDocId);

  useEffect(() => {
    void loadLibrary();
  }, [loadLibrary]);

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

  // Global SSE: engine availability (informational only until M5/M6).
  useEffect(() => {
    const sub = subscribeToEvents(globalEventsUrl(), {
      "engine.status": (entries: EngineStatusEntry[]) => setEngineStatuses(entries),
    });
    return () => sub.close();
  }, [setEngineStatuses]);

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

  return (
    <div className="app">
      <aside className="sidebar">
        <div className="sidebar-header">
          <h1>Local Speechify</h1>
        </div>
        <StatusBanner engines={engineStatuses} />
        <Upload onUploaded={(docId) => navigateToDoc(docId)} />
        <Library currentDocId={hashDocId} onSelect={(docId) => navigateToDoc(docId)} />
      </aside>
      <main className="main">
        {hashDocId ? (
          <Reader />
        ) : (
          <div className="main-empty">Select a document, or upload a PDF to get started.</div>
        )}
      </main>
    </div>
  );
}
