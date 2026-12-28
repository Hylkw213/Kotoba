/** Choosing one book from the library: a click on it does it. */

import { useState } from "react";
import * as api from "../api/client";
import type { Document } from "../api/types";
import { normalizeForSearch } from "../lib/bookSearch";
import { languageName } from "../lib/language";
import { Button, ButtonRow, EmptyState, Hint, ItemRow, SearchField, type CoverSize } from "../ui";
import { CoverThumb } from "./CoverThumb";

export function BookCover({ doc, size = "2xl" }: { doc: Document; size?: CoverSize }) {
  return <CoverThumb size={size} src={api.docCoverUrl(doc.id, doc.cover_version)} hasCover={doc.has_cover} />;
}

export function BookPicker({ books, title, empty, onPick, onBack }: {
  books: Document[];
  title: string;
  /** Said when there is no book to choose. */
  empty: string;
  onPick: (doc: Document) => void;
  onBack: () => void;
}) {
  const [query, setQuery] = useState("");
  const q = normalizeForSearch(query.trim());
  const shown = books.filter((d) => !q || [d.title, d.author].some((t) => t && normalizeForSearch(t).includes(q)));
  return (
    <>
      <p className="edition-title">{title}</p>
      {books.length > 8 && <SearchField value={query} onChange={setQuery} label="Search your books" />}
      {books.length === 0 ? (
        <Hint size="md">{empty}</Hint>
      ) : (
        <div className="edition-books">
          {shown.map((d) => (
            <ItemRow
              key={d.id}
              className="edition-book"
              onPick={() => onPick(d)}
              cover={<BookCover doc={d} size="sm" />}
              title={d.title}
              meta={[d.author, d.language ? languageName(d.language) : "Language not known"].filter(Boolean).join(" · ")}
            />
          ))}
          {shown.length === 0 && <EmptyState>No book found.</EmptyState>}
        </div>
      )}
      <ButtonRow align="end">
        <Button onClick={onBack}>Back</Button>
      </ButtonRow>
    </>
  );
}
