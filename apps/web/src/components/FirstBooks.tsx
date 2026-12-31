import type { ReactNode } from "react";
import { useSetupStore } from "../store/setup";
import { EmptyState } from "../ui";
import { BooksFolderChoice, BooksFolderHint } from "./BooksFolderChoice";

/** The library page of a new user, in the desktop app: where are your books?
 * A folder isn't needed: a book can also be added by itself (`addBook`). */
export function FirstBooks({ onFolder, addBook }: { onFolder: (folder: string) => void | Promise<void>; addBook?: ReactNode }) {
  const refused = useSetupStore((s) => s.folderRefused);
  return (
    <EmptyState title="Where are your books?" action={<BooksFolderChoice key={refused} refused={refused} onFolder={onFolder} more={addBook} />}>
      <BooksFolderHint />
    </EmptyState>
  );
}
