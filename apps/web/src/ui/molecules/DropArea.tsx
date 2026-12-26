import { useState, type HTMLAttributes, type ReactNode } from "react";
import { isDragFromPage } from "../../lib/useWindowDrop";
import { cx } from "../cx";
import "./DropArea.css";

/** Where files can be dropped: a dashed frame that lights up under a drag.
 * Put a <FilePicker> in it for whoever doesn't drag. `center` fills its
 * place and centres what is in it. A drop here isn't also one on the window
 * (`useWindowDrop`). */
export function DropArea({
  onFiles,
  center,
  className,
  children,
  ...rest
}: Omit<HTMLAttributes<HTMLDivElement>, "onDrop"> & {
  onFiles: (files: File[]) => void;
  center?: boolean;
  children: ReactNode;
}) {
  const [over, setOver] = useState(false);
  return (
    <div
      className={cx("ui-drop-area", center && "ui-drop-area--center", over && "ui-drop-area--over", className)}
      onDragOver={(e) => {
        if (isDragFromPage()) return;
        e.preventDefault();
        setOver(true);
      }}
      onDragLeave={(e) => {
        // Onto something inside it is not out of it.
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setOver(false);
      }}
      onDrop={(e) => {
        e.preventDefault();
        setOver(false);
        if (isDragFromPage()) return;
        const files = [...e.dataTransfer.files];
        if (files.length > 0) onFiles(files);
      }}
      {...rest}
    >
      {children}
    </div>
  );
}
