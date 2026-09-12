import { useReaderStore } from "../store/reader";
import type { Document } from "../api/types";

const STATUS_LABEL: Record<Document["status"], string> = {
  uploaded: "queued",
  extracting: "extracting",
  ready: "ready",
  failed: "failed",
};

export function Library({
  currentDocId,
  onSelect,
}: {
  currentDocId: string | null;
  onSelect: (docId: string) => void;
}) {
  const documents = useReaderStore((s) => s.documents);
  const removeDocument = useReaderStore((s) => s.removeDocument);

  if (documents.length === 0) {
    return <div className="library-empty">No documents yet — upload a PDF to get started.</div>;
  }

  return (
    <div className="library">
      {documents.map((doc) => (
        <div
          key={doc.id}
          className={`library-item${doc.id === currentDocId ? " active" : ""}`}
          onClick={() => onSelect(doc.id)}
          title={doc.error ?? undefined}
        >
          <span className="library-item-title">{doc.title}</span>
          <span className={`badge ${doc.status}`}>{STATUS_LABEL[doc.status]}</span>
          <button
            className="library-item-delete"
            aria-label={`Delete ${doc.title}`}
            onClick={(e) => {
              e.stopPropagation();
              if (confirm(`Delete "${doc.title}"? This can't be undone.`)) {
                void removeDocument(doc.id);
              }
            }}
          >
            ✕
          </button>
        </div>
      ))}
    </div>
  );
}
