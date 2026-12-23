import { forwardRef, type AnchorHTMLAttributes, type ButtonHTMLAttributes, type ReactNode } from "react";
import { IconClose } from "../../components/modalIcons";
import { cx } from "../cx";
import "./IconButton.css";

type IconButtonProps = Omit<ButtonHTMLAttributes<HTMLButtonElement>, "aria-label"> & {
  /** The accessible name: an icon button has no text of its own. */
  label: string;
  /** default: muted, a grey square on hover (toolbars). quiet: round, the
   * colour of the text around it, never a background (the player bar).
   * overlay: round on a filled disc, for sitting on a cover. play: the
   * filled round play/pause button. */
  variant?: "default" | "quiet" | "overlay" | "play";
  /** xs 20px (inside a line of text: a notice's ✕), sm 28px, md 32px, lg
   * 36px (the player bar's play button). */
  size?: "xs" | "sm" | "md" | "lg";
  round?: boolean;
  /** Shown as on: its menu is open, or the thing it toggles is on (use
   * `aria-pressed` too for a toggle). */
  active?: boolean;
  children: ReactNode;
};

/** A button that holds only an icon. */
export const IconButton = forwardRef<HTMLButtonElement, IconButtonProps>(function IconButton(
  { label, variant = "default", size = "md", round, active, className, children, type = "button", ...rest },
  ref,
) {
  return (
    <button
      ref={ref}
      type={type}
      aria-label={label}
      className={cx(
        "ui-icon-button",
        variant !== "default" && `ui-icon-button--${variant}`,
        size !== "md" && `ui-icon-button--${size}`,
        round && "ui-icon-button--round",
        active && "ui-icon-button--active",
        className,
      )}
      {...rest}
    >
      {children}
    </button>
  );
});

/** The ✕ in the corner of every dialog and panel. Keeps the `modal-close`
 * class, which the dialogs' own CSS and tests look for. */
export function CloseButton({ onClick, className, label = "Close" }: { onClick: () => void; className?: string; label?: string }) {
  return (
    <IconButton label={label} size="sm" round className={cx("modal-close", className)} onClick={onClick}>
      <IconClose />
    </IconButton>
  );
}

/** A link that looks like an <IconButton> (a download). */
export function IconLink({
  label,
  className,
  children,
  ...rest
}: Omit<AnchorHTMLAttributes<HTMLAnchorElement>, "aria-label"> & { label: string; children: ReactNode }) {
  return (
    <a aria-label={label} className={cx("ui-icon-button", className)} {...rest}>
      {children}
    </a>
  );
}
