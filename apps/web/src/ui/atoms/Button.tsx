import { forwardRef, type AnchorHTMLAttributes, type ButtonHTMLAttributes } from "react";
import { cx } from "../cx";
import "./Button.css";

export type ButtonVariant =
  | "primary"
  | "secondary"
  | "danger"
  | "destructive"
  | "ghost"
  | "link"
  | "quiet"
  | "inverse"
  | "play";

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & {
  /** primary: the one main action (filled). secondary: everything else
   * (outlined; filled on a settings card). danger: deletes something (red
   * text). destructive: the main action deletes something (filled red).
   * ghost: a quiet text button with no outline (Hide). link: underlined
   * text inside a sentence or a status line (Retry, Show details). quiet:
   * plain text with no box, in a bar of controls (the player's 1.0×
   * and Voice). inverse: on an inverted surface (a toast's Undo). play: the
   * filled play colour as a pill-ish call to action (Back to current
   * position). */
  variant?: ButtonVariant;
  /** sm 28px (list rows), md 32px, lg 36px (a dialog's or bar's main actions). */
  size?: "sm" | "md" | "lg";
  /** Fully rounded ends (the floating selection bar, chips of actions). */
  pill?: boolean;
  /** Floats over the page: a shadow under it (Back to current position). */
  floating?: boolean;
};

/** The app's text button. Its look lives in Button.css only: a feature's
 * own class on it is for layout (margins, width) and tests, never colour,
 * border or size. */
export function buttonClass(
  variant: ButtonVariant,
  size: "sm" | "md" | "lg",
  pill: boolean | undefined,
  className?: string,
  floating?: boolean,
) {
  return cx(
    "ui-button",
    `ui-button--${variant}`,
    size !== "md" && `ui-button--${size}`,
    pill && "ui-button--pill",
    floating && "ui-button--floating",
    className,
  );
}

export const Button = forwardRef<HTMLButtonElement, ButtonProps>(function Button(
  { variant = "secondary", size = "md", pill, floating, className, type = "button", ...rest },
  ref,
) {
  return (
    <button
      ref={ref}
      type={type}
      className={buttonClass(variant, size, pill, className, floating)}
      {...rest}
    />
  );
});

/** A link that looks like a <Button> (a download that is ready). */
export function ButtonLink({
  variant = "secondary",
  size = "md",
  pill,
  className,
  ...rest
}: AnchorHTMLAttributes<HTMLAnchorElement> & Pick<ButtonProps, "variant" | "size" | "pill">) {
  return <a className={buttonClass(variant, size, pill, className)} {...rest} />;
}
