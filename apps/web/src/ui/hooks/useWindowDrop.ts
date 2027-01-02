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

/** The files that were dropped, those in a dropped folder included. Asked for
 * during the event: after it the list of what was dropped is empty. */
function filesOf(data: DataTransfer): File[] | Promise<File[]> {
  const files = [...data.files];
  const entries = [...(data.items ?? [])].map((i) => i.webkitGetAsEntry?.() ?? null).filter((e) => e !== null);
  if (!entries.some((e) => e.isDirectory)) return files;
  return Promise.all(entries.map(inside)).then((all) => all.flat());
}

async function inside(entry: FileSystemEntry): Promise<File[]> {
  if (entry.name.startsWith(".")) return [];
  try {
    if (entry.isFile) {
      const file = await new Promise<File>((ok, no) => (entry as FileSystemFileEntry).file(ok, no));
      // As an <input> that takes folders says it; a dropped file doesn't.
      const path = entry.fullPath.replace(/^\//, "");
      if (path.includes("/")) Object.defineProperty(file, "webkitRelativePath", { value: path });
      return [file];
    }
    const reader = (entry as FileSystemDirectoryEntry).createReader();
    const found: FileSystemEntry[] = [];
    // It gives them in batches; an empty one is the end.
    for (;;) {
      const batch = await new Promise<FileSystemEntry[]>((ok, no) => reader.readEntries(ok, no));
      if (batch.length === 0) break;
      found.push(...batch);
    }
    return (await Promise.all(found.map(inside))).flat();
  } catch {
    return []; // gone, or not allowed
  }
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
      const take = (files: File[]) => {
        if (files.length > 0) latest.current(files);
      };
      const files = filesOf(e.dataTransfer!);
      if (Array.isArray(files)) take(files);
      else void files.then(take);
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
