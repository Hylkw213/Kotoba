import { useEffect, useRef } from "react";

// A drag that started inside the app: the browser hands a dragged image (a
// book's cover) over as a file too, which then read as a dropped book and
// opened Uploads with an unsupported-file error (#336). Only files from
// outside the window count.
let fromPage = false;
if (typeof window !== "undefined") {
  window.addEventListener("dragstart", () => (fromPage = true), true);
  window.addEventListener("dragend", () => (fromPage = false), true);
}

/** Whether the drag going on started inside the app rather than outside it. */
export function isDragFromPage(): boolean {
  return fromPage;
}

function hasFiles(e: DragEvent): boolean {
  return !fromPage && !!e.dataTransfer && [...e.dataTransfer.types].includes("Files");
}

/** Who gets a drop: the last one mounted (a dialog over the page). */
const takers: object[] = [];

/** Files dropped anywhere in the window, outside a drop area of its own (one
 * that calls `preventDefault` on its drop, as `Upload` does): dropping books
 * on the library or a book did nothing (#219). Also keeps the browser from
 * opening a dropped file in place of the app. A dialog that takes files
 * itself uses this too: while it is up they are its own. */
export function useWindowDrop(onFiles: (files: File[]) => void): void {
  const latest = useRef(onFiles);
  latest.current = onFiles;
  useEffect(() => {
    const me = {};
    takers.push(me);
    function over(e: DragEvent): void {
      if (!hasFiles(e)) return;
      e.preventDefault();
      e.dataTransfer!.dropEffect = "copy";
    }
    function drop(e: DragEvent): void {
      if (takers.at(-1) !== me || e.defaultPrevented || !hasFiles(e)) return;
      e.preventDefault();
      const files = [...(e.dataTransfer?.files ?? [])];
      if (files.length > 0) latest.current(files);
    }
    window.addEventListener("dragover", over);
    window.addEventListener("drop", drop);
    return () => {
      takers.splice(takers.indexOf(me), 1);
      window.removeEventListener("dragover", over);
      window.removeEventListener("drop", drop);
    };
  }, []);
}
