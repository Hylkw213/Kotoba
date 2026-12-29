import { useEffect } from "react";
import { useReaderStore } from "../store/reader";
import { useReadNextStore } from "../store/readNext";
import { isFinished } from "./collections";

/** Keeps the Read next list right: it changes by itself when a book is
 * finished, deleted or put back. (App adds the api's own events.) */
export function useReadNextSync(): void {
  const books = useReaderStore((s) => s.documents.map((d) => (isFinished(d) ? `${d.id}!` : d.id)).sort().join(","));
  useEffect(() => {
    void useReadNextStore.getState().load();
  }, [books]);
}
