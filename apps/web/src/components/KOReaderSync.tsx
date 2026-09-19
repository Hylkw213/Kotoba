import { useRef, useState } from "react";
import { useReaderStore } from "../store/reader";
import "../styles/koreader-sync.css";

/**
 * KOReaderSync component: UI for exporting/importing reading position
 * between Kotoba and KOReader-compatible devices/apps.
 *
 * Features:
 * - Display current document's reading position
 * - Export position as JSON or Lua format
 * - Import position from KOReader files
 * - Show last sync time
 * - Optional periodic auto-export to clipboard/file
 */
export function KOReaderSync() {
  const currentDoc = useReaderStore((s) => s.currentDoc);
  const text = useReaderStore((s) => s.text);
  const exportToKOReader = useReaderStore((s) => s.exportToKOReader);
  const importFromKOReader = useReaderStore((s) => s.importFromKOReader);
  const lastKOReaderSync = useReaderStore((s) => s.lastKOReaderSync);

  const fileInputRef = useRef<HTMLInputElement>(null);
  const [exporting, setExporting] = useState(false);
  const [importing, setImporting] = useState(false);
  const [importMessage, setImportMessage] = useState<{ text: string; type: "success" | "error" } | null>(null);

  if (!currentDoc || !text) {
    return null;
  }

  const lastSync = lastKOReaderSync[currentDoc.id];
  const formattedSyncTime = lastSync ? new Date(lastSync).toLocaleString() : "Never";

  // Get current chapter info
  const currentChapter = text.chapters[0]; // Default to first chapter
  const chapterInfo =
    currentDoc.position_sentence_id && text.blocks.length > 0
      ? text.blocks
          .find((b) => b.sentences.some((s) => s.id === currentDoc.position_sentence_id))
          ?.chapter_id
      : null;
  const displayChapter =
    text.chapters.find((c) => c.id === chapterInfo) || currentChapter || { title: "Unknown" };

  // Format progress percentage
  const progress = currentDoc.position_sentence_id
    ? Math.round(
        (currentDoc.position_offset_s / Math.max(1, currentDoc.total_words || 1)) * 100,
      )
    : 0;

  async function handleExport(format: "json" | "lua") {
    setExporting(true);
    try {
      await exportToKOReader(format);
    } finally {
      setExporting(false);
    }
  }

  async function handleImportClick() {
    fileInputRef.current?.click();
  }

  async function handleFileSelected(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;

    setImporting(true);
    setImportMessage(null);
    try {
      const result = await importFromKOReader(file);
      setImportMessage({
        text: result.message,
        type: result.success ? "success" : "error",
      });
      // Clear message after 5 seconds
      setTimeout(() => setImportMessage(null), 5000);
    } finally {
      setImporting(false);
    }
    // Reset file input
    if (fileInputRef.current) {
      fileInputRef.current.value = "";
    }
  }

  return (
    <div className="koreader-sync">
      <div className="koreader-sync-header">
        <h3>KOReader Sync</h3>
      </div>

      <div className="koreader-sync-status">
        <div className="status-item">
          <label>Document:</label>
          <span>{currentDoc.title}</span>
        </div>
        <div className="status-item">
          <label>Current Chapter:</label>
          <span>{displayChapter.title}</span>
        </div>
        <div className="status-item">
          <label>Progress:</label>
          <span>{progress}%</span>
        </div>
        <div className="status-item">
          <label>Last Synced:</label>
          <span>{formattedSyncTime}</span>
        </div>
      </div>

      <div className="koreader-sync-actions">
        <div className="action-group">
          <label className="action-label">Export Position:</label>
          <div className="button-group">
            <button
              onClick={() => handleExport("json")}
              disabled={exporting}
              className="koreader-button"
              title="Export reading position as JSON (universal format)"
            >
              {exporting ? "Exporting…" : "JSON"}
            </button>
            <button
              onClick={() => handleExport("lua")}
              disabled={exporting}
              className="koreader-button"
              title="Export reading position as Lua (KOReader native format)"
            >
              {exporting ? "Exporting…" : "Lua"}
            </button>
          </div>
        </div>

        <div className="action-group">
          <label className="action-label">Import Position:</label>
          <div className="button-group">
            <button
              onClick={handleImportClick}
              disabled={importing}
              className="koreader-button import-button"
              title="Import reading position from KOReader file"
            >
              {importing ? "Importing…" : "Choose File"}
            </button>
            <input
              ref={fileInputRef}
              type="file"
              accept=".json,.lua"
              onChange={handleFileSelected}
              style={{ display: "none" }}
              aria-label="Import KOReader position file"
            />
          </div>
        </div>
      </div>

      {importMessage && (
        <div className={`koreader-sync-message koreader-sync-message-${importMessage.type}`}>
          {importMessage.text}
        </div>
      )}

      <div className="koreader-sync-info">
        <p>
          Export your reading position to sync with KOReader devices or import positions from KOReader
          to resume reading on this device.
        </p>
        <p>
          <strong>Formats:</strong>
        </p>
        <ul>
          <li>
            <strong>JSON:</strong> Universal format, human-readable and suitable for most devices
          </li>
          <li>
            <strong>Lua:</strong> KOReader native format (metadata.lua table syntax)
          </li>
        </ul>
      </div>
    </div>
  );
}
