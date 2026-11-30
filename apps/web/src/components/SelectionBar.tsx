import { useState } from "react";
import { IconEllipsis } from "./icons";

/** The Library's selection-mode action bar: sticks to the bottom of the
 * library pane (so it sits above the docked player), says what is selected
 * and offers the one verb, Download, plus a few neighbours. */
export function SelectionBar({
  selected,
  alreadyDownloaded,
  downloadable,
  confirming,
  onDownload,
  onDownloadNext,
  onConfirm,
  onCancelConfirm,
  onAddToCollection,
  onMarkFinished,
  onDone,
}: {
  /** Books selected. */
  selected: number;
  /** Of those, how many are already downloaded or queued (skipped). */
  alreadyDownloaded: number;
  /** Books a Download would actually add. */
  downloadable: number;
  /** A large download awaits confirmation (`downloadable` books). */
  confirming: boolean;
  onDownload: () => void;
  onDownloadNext: () => void;
  onConfirm: () => void;
  onCancelConfirm: () => void;
  onAddToCollection: () => void;
  onMarkFinished: () => void;
  onDone: () => void;
}) {
  const [moreOpen, setMoreOpen] = useState(false);
  const none = selected === 0;

  if (confirming) {
    return (
      <div className="selection-bar selection-bar-confirm" role="group" aria-label="Confirm download">
        <p className="selection-bar-confirm-text">
          That&rsquo;s a lot of audio to make on this computer &mdash; it can take hours. Download {downloadable} books?
        </p>
        <div className="selection-bar-actions">
          <button type="button" className="selection-primary" onClick={onConfirm}>
            Download
          </button>
          <button type="button" className="selection-secondary" onClick={onCancelConfirm}>
            Cancel
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="selection-bar" role="toolbar" aria-label="Selection actions">
      <span className="selection-bar-count">
        {selected} selected
        {alreadyDownloaded > 0 && <span className="selection-bar-note"> · {alreadyDownloaded} already in Downloads</span>}
      </span>
      <div className="selection-bar-actions">
        <button
          type="button"
          className="selection-primary"
          disabled={downloadable === 0}
          onClick={onDownload}
          title={
            !none && downloadable === 0
              ? "Everything selected is already downloaded or queued"
              : alreadyDownloaded > 0
                ? "Books that are already downloaded or queued are skipped"
                : undefined
          }
        >
          {alreadyDownloaded > 0 && downloadable > 0 ? `Download ${downloadable}` : "Download"}
        </button>
        <div className={`selection-extra${moreOpen ? " open" : ""}`}>
          <button type="button" className="selection-secondary" disabled={downloadable === 0} onClick={onDownloadNext}>
            Download next
          </button>
          <button type="button" className="selection-secondary" disabled={none} onClick={onAddToCollection}>
            Add to collection…
          </button>
          <button type="button" className="selection-secondary" disabled={none} onClick={onMarkFinished}>
            Mark as finished
          </button>
        </div>
        <button
          type="button"
          className="selection-secondary selection-more"
          aria-label="More actions"
          aria-expanded={moreOpen}
          onClick={() => setMoreOpen((o) => !o)}
        >
          <IconEllipsis />
        </button>
        <button type="button" className="selection-secondary selection-done" onClick={onDone}>
          Done
        </button>
      </div>
    </div>
  );
}
