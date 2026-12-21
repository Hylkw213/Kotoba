import { useEffect, useRef } from "react";

function hasFiles(e: DragEvent): boolean {
  return !!e.dataTransfer && [...e.dataTransfer.types].includes("Files");
}

/** Files dropped anywhere in the window, outside a drop area of its own (one
 * that calls `preventDefault` on its drop, as `Upload` does): dropping books
 * on the library or a book did nothing (#219). Also keeps the browser from
 * opening a dropped file in place of the app. */
export function useWindowDrop(onFiles: (files: File[]) => void): void {
  const latest = useRef(onFiles);
  latest.current = onFiles;
  useEffect(() => {
    function over(e: DragEvent): void {
      if (!hasFiles(e)) return;
      e.preventDefault();
      e.dataTransfer!.dropEffect = "copy";
    }
    function drop(e: DragEvent): void {
      if (e.defaultPrevented || !hasFiles(e)) return;
      e.preventDefault();
      const files = [...(e.dataTransfer?.files ?? [])];
      if (files.length > 0) latest.current(files);
    }
    window.addEventListener("dragover", over);
    window.addEventListener("drop", drop);
    return () => {
      window.removeEventListener("dragover", over);
      window.removeEventListener("drop", drop);
    };
  }, []);
}
