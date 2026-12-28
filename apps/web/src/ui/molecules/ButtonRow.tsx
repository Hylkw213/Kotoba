import type { HTMLAttributes, ReactNode } from "react";
import { cx } from "../cx";
import "./ButtonRow.css";

type RowProps = HTMLAttributes<HTMLDivElement> & {
  /** Sits at the other end of the row (Delete, Listen). */
  start?: ReactNode;
  children?: ReactNode;
};

/** Buttons that belong together, side by side; they wrap when there is no
 * room. `align="end"` for the answer to a form or a dialog, `"start"`
 * (default) under a text. */
export function ButtonRow({ align = "start", start, className, children, ...rest }: RowProps & { align?: "start" | "end" }) {
  return (
    <div className={cx("ui-button-row", align === "end" && "ui-button-row--end", className)} {...rest}>
      {start != null && start !== false && <span className="ui-button-row-start">{start}</span>}
      {children}
    </div>
  );
}

/** The bar at the bottom of a <Modal> with its buttons, the main one last.
 * It stays in view while the dialog's body scrolls. */
export function ModalFooter({ className, ...rest }: RowProps) {
  return <ButtonRow align="end" className={cx("ui-modal-footer", className)} {...rest} />;
}
