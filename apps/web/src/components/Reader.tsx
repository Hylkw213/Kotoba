import { useReaderStore } from "../store/reader";
import { TextView } from "./TextView";
import { PlayerBar } from "./PlayerBar";
import { PlayerProvider } from "../player/PlayerContext";

export function Reader() {
  const currentDoc = useReaderStore((s) => s.currentDoc);
  const text = useReaderStore((s) => s.text);
  const docLoading = useReaderStore((s) => s.docLoading);
  const extraction = useReaderStore((s) => s.extraction);
  const currentChapterId = useReaderStore((s) => s.currentChapterId);
  const setCurrentChapter = useReaderStore((s) => s.setCurrentChapter);

  if (!currentDoc) {
    return <div className="reader-empty">Loading…</div>;
  }

  if (currentDoc.status === "failed") {
    return <div className="reader-error">Extraction failed: {currentDoc.error ?? "unknown error"}</div>;
  }

  if (currentDoc.status !== "ready" || !text) {
    return (
      <div className="reader-empty">
        <div>
          <div>{docLoading ? "Loading…" : "Extracting…"}</div>
          {extraction && (
            <div className="extraction-banner">
              {extraction.stage}
              {extraction.pct != null ? ` — ${extraction.pct.toFixed(0)}%` : "…"}
            </div>
          )}
        </div>
      </div>
    );
  }

  const chapterId = currentChapterId ?? text.chapters[0]?.id;

  return (
    <PlayerProvider>
      <div className="reader">
        <nav className="chapter-nav" aria-label="Chapters">
          {text.chapters.map((ch) => (
            <button
              key={ch.id}
              className={`chapter-nav-item${ch.id === chapterId ? " active" : ""}`}
              onClick={() => setCurrentChapter(ch.id)}
            >
              {ch.title}
            </button>
          ))}
        </nav>
        <div style={{ flex: 1, minWidth: 0, display: "flex", flexDirection: "column" }}>
          <div className="reader-column-wrap">
            {chapterId && <TextView text={text} chapterId={chapterId} />}
          </div>
          <PlayerBar />
        </div>
      </div>
    </PlayerProvider>
  );
}
