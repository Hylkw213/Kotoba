import type { ButtonHTMLAttributes, ReactNode } from "react";
import { IconClose } from "../../components/modalIcons";
import { cx } from "../cx";
import "./IconButton.css";

type IconButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & {
  /** The accessible name: an icon button has no text of its own. */
  label: string;
  children: ReactNode;
};

/** A round, borderless button that holds only an icon. */
export function IconButton({ label, className, children, type = "button", ...rest }: IconButtonProps) {
  return (
    <button type={type} aria-label={label} className={cx("ui-icon-button", className)} {...rest}>
      {children}
    </button>
  );
}

/** The ✕ in the corner of every dialog and panel. Keeps the `modal-close`
 * class, which the dialogs' own CSS and tests look for. */
export function CloseButton({ onClick, className }: { onClick: () => void; className?: string }) {
  return (
    <IconButton label="Close" className={cx("modal-close", className)} onClick={onClick}>
      <IconClose />
    </IconButton>
  );
}
