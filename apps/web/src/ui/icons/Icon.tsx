import type { ReactNode, SVGProps } from "react";

export type IconProps = Omit<SVGProps<SVGSVGElement>, "ref" | "children"> & {
  /** Drawn size in px (width and height). */
  size?: number;
};

/** The one frame every icon draws in: a square of `grid` units, stroked (or
 * filled) in `currentColor`, so the button around it sets its colour.
 * `aria-hidden`: the button carries the name. */
export function Icon({
  size = 16,
  grid = 16,
  weight = 1.6,
  filled = false,
  children,
  ...rest
}: IconProps & {
  grid?: 16 | 24;
  /** Stroke width, in grid units. */
  weight?: number;
  /** Solid shape, no stroke. */
  filled?: boolean;
  children: ReactNode;
}) {
  return (
    <svg
      width={size}
      height={size}
      viewBox={`0 0 ${grid} ${grid}`}
      fill={filled ? "currentColor" : "none"}
      stroke={filled ? "none" : "currentColor"}
      strokeWidth={weight}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
      {...rest}
    >
      {children}
    </svg>
  );
}
