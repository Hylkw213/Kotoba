/**
 * Phone library: search + browse every document (both ad-hoc uploads and
 * auto-imported library books -- desktop's "Documents"/"Library" tab
 * split doesn't carry over, since there's no upload flow on the phone to
 * separate from). Composes the existing `Library` grid component
 * (`src/components/Library.tsx`) exactly as `App.tsx` does -- it already
 * takes `currentDocId`/`onSelect`/`filter`/`emptyMessage` as props and
 * owns its own synthesis-progress polling/badges, so there is nothing
 * mobile-specific to reimplement here, only a search box on top.
 *
 * No per-book download/offline controls here -- that's M7.4's. Where
 * they land is the `library-item` card `Library.tsx` already renders per
 * document; nothing needs to change in THIS file for M7.4 to add its own
 * button there.
 */

import { useState } from "react";
import { Library } from "../../src/components/Library";
import type { Document } from "../../src/api/types";

export function MobileLibrary({ onSelect }: { onSelect: (docId: string) => void }) {
  const [query, setQuery] = useState("");

  const trimmed = query.trim().toLowerCase();
  const filter = trimmed ? (d: Document) => d.title.toLowerCase().includes(trimmed) : undefined;

  return (
    <div className="mobile-library">
      <div className="mobile-library-search-row">
        <input
          type="search"
          className="mobile-library-search"
          placeholder="Search your library"
          aria-label="Search your library"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
      </div>
      <div className="mobile-library-grid-wrap">
        <Library
          currentDocId={null}
          onSelect={onSelect}
          filter={filter}
          emptyMessage={
            trimmed ? `No books match "${query}"` : "No documents yet. Upload from the desktop app to get started."
          }
        />
      </div>
    </div>
  );
}
