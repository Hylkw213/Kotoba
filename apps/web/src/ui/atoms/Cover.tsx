import type { ReactNode } from "react";
import { cx } from "../cx";
import "./Cover.css";

export type CoverSize = "xs" | "sm" | "md" | "lg" | "xl" | "2xl" | "hero";

/** A book's cover, with one frame everywhere: rounded, a soft shadow and a
 * hairline so a pale cover doesn't melt into the page. Without `src` it is a
 * plain tile, with the `title` or a short `mark` ("PDF") on it.
 * - `size` xs 24px wide, sm 32, md 40 (a list row), lg 56, xl 64, 2xl 88;
 *   `hero` is as wide as the picture (set the height); none fills the width
 *   (a card in the library).
 * - `square` crops it to a square (the player bars).
 * - `lift` raises it while its card is hovered, `selected` outlines it.
 * - children sit on top of it (badges, a tick). */
export function Cover({
  src,
  size,
  square,
  lift,
  selected,
  fade,
  title,
  mark,
  lazy,
  onError,
  className,
  children,
}: {
  src?: string | null;
  size?: CoverSize;
  square?: boolean;
  lift?: boolean;
  selected?: boolean;
  /** Fade the picture in (it was just loaded). */
  fade?: boolean;
  title?: string;
  mark?: string;
  lazy?: boolean;
  onError?: () => void;
  className?: string;
  children?: ReactNode;
}) {
  return (
    <span
      className={cx(
        "ui-cover",
        size && `ui-cover--${size}`,
        square && "ui-cover--square",
        lift && "ui-cover--lift",
        selected && "ui-cover--selected",
        className,
      )}
    >
      {src ? (
        <img
          className={cx("ui-cover-image", fade && "ui-cover-image--fade")}
          src={src}
          alt=""
          decoding="async"
          loading={lazy ? "lazy" : undefined}
          onError={onError}
        />
      ) : (
        <span className="ui-cover-blank" aria-hidden="true">
          {title && <span className="ui-cover-title" dir="auto">{title}</span>}
          {mark && <span className="ui-cover-mark">{mark}</span>}
        </span>
      )}
      {children}
    </span>
  );
}
