import type { SVGProps } from "react";
import { Icon } from "./Icon";

/** 18px on a 24 grid, 1.6 stroke; `filled` fills the shape too. */
function Svg({ filled, fill: _fill, children, ...props }: Omit<SVGProps<SVGSVGElement>, "ref"> & { filled?: boolean }) {
  return (
    <Icon size={18} grid={24} {...props} fill={filled ? "currentColor" : "none"}>
      {children}
    </Icon>
  );
}

/** Ribbon bookmark; `filled` for the margin marker / a saved state. */
export function BookmarkGlyph({ filled, ...p }: SVGProps<SVGSVGElement> & { filled?: boolean }) {
  return (
    <Svg filled={filled} {...p}>
      <path d="M7 4h10a1 1 0 0 1 1 1v15l-6-4-6 4V5a1 1 0 0 1 1-1z" />
    </Svg>
  );
}

/** Ribbon with a plus: the player bar's "add bookmark" button. */
export function BookmarkAddGlyph(p: SVGProps<SVGSVGElement>) {
  return (
    <Svg {...p}>
      <path d="M7 4h10a1 1 0 0 1 1 1v15l-6-4-6 4V5a1 1 0 0 1 1-1z" />
      <path d="M12 8v5M9.5 10.5h5" />
    </Svg>
  );
}

export function BookmarkListGlyph(p: SVGProps<SVGSVGElement>) {
  return (
    <Svg {...p}>
      <path d="M6 4h8a1 1 0 0 1 1 1v14l-5-3.3L5 19V5a1 1 0 0 1 1-1z" transform="translate(1 0)" />
      <path d="M18.5 6v10" />
    </Svg>
  );
}
