import { useEffect, useRef } from "react";
import { EXTENSIONS, MIME_TYPES, runSummary, useUploadsStore } from "../store/uploads";
import { Button, ErrorText, HiddenFileInput, Hint, Menu, MenuItem, useDropdown } from "../ui";
import { IconNavBooks, IconTranslation } from "../ui/icons";

/** "Add book…" in the library's title row: files to listen to, one or many, or
 * a book to learn a language with. */
export function AddBooksButton({ onFiles, onLearn, primary = false }: { onFiles: (files: File[]) => void; onLearn: () => void; primary?: boolean }) {
  const input = useRef<HTMLInputElement>(null);
  const menu = useDropdown();
  return (
    <span ref={menu.wrapRef}>
      <Button ref={menu.triggerRef} variant={primary ? "primary" : "secondary"} {...menu.triggerProps}>
        Add book…
      </Button>
      <HiddenFileInput
        ref={input}
        multiple
        accept={[...MIME_TYPES, ...EXTENSIONS].join(",")}
        onChange={(e) => {
          const files = [...(e.target.files ?? [])];
          if (input.current) input.current.value = ""; // the same file again is a change, too
          if (files.length > 0) onFiles(files);
        }}
      />
      {menu.open && (
        <Menu label="Add book" anchor={menu.triggerRef} className="add-book-menu" onClose={menu.close}>
          <MenuItem
            icon={<IconNavBooks />}
            description="Choose one or more files"
            onSelect={() => {
              menu.close(true);
              input.current?.click();
            }}
          >
            Books to listen to
          </MenuItem>
          <MenuItem
            icon={<IconTranslation />}
            description="With its translation beside it"
            onSelect={() => {
              menu.close(true);
              onLearn();
            }}
          >
            A book to learn a language with
          </MenuItem>
        </Menu>
      )}
    </span>
  );
}

/** How adding is coming along, and what couldn't be read. Nothing for a single
 * book that went well: it is on the page. */
export function AddBooksStatus() {
  const { running, done, total, run, clear } = useUploadsStore();
  // Read once: not there any more on the next visit.
  useEffect(() => clear, [clear]);
  if (running) return <Hint className="add-books-status" role="status">{total > 1 ? `Adding ${Math.min(done + 1, total)} of ${total}…` : "Adding…"}</Hint>;
  if (run.failed.length > 0) return <ErrorText className="add-books-status" role="status">{runSummary(run)}</ErrorText>;
  return run.added.length > 1 ? <Hint className="add-books-status" role="status">{runSummary(run)}</Hint> : null;
}
