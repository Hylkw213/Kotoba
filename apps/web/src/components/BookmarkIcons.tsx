import type { SVGProps } from "react";

function Svg({ filled, ...props }: SVGProps<SVGSVGElement> & { filled?: boolean }) {
  return (
    <svg
      viewBox="0 0 24 24"
      width="18"
      height="18"
      fill={filled ? "currentColor" : "none"}
      stroke="currentColor"
      strokeWidth="1.6"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
      {...props}
    />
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
