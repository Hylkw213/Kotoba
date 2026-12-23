/* Small stroke icons: the ✕, checks, play/stop in lists, the star. 16px
 * on a 16 grid, 1.8 stroke. */
import type { SVGProps } from "react";
import { Icon } from "./Icon";

function Svg({ children, ...props }: Omit<SVGProps<SVGSVGElement>, "ref">) {
  return (
    <Icon weight={1.8} {...props}>
      {children}
    </Icon>
  );
}

export function IconClose(props: SVGProps<SVGSVGElement>) {
  return (
    <Svg {...props}>
      <path d="M4 4l8 8M12 4l-8 8" />
    </Svg>
  );
}

export function IconCheck(props: SVGProps<SVGSVGElement>) {
  return (
    <Svg {...props}>
      <path d="M3.5 8.5l3 3 6-7" />
    </Svg>
  );
}


export function IconPlay(props: SVGProps<SVGSVGElement>) {
  return (
    <Svg {...props} fill="currentColor" stroke="none">
      <path d="M5 3.2v9.6a.6.6 0 0 0 .9.5l7.6-4.8a.6.6 0 0 0 0-1L5.9 2.7a.6.6 0 0 0-.9.5z" />
    </Svg>
  );
}

export function IconStop(props: SVGProps<SVGSVGElement>) {
  return (
    <Svg {...props} fill="currentColor" stroke="none">
      <rect x="4" y="4" width="8" height="8" rx="1.5" />
    </Svg>
  );
}


export function IconTrash(props: SVGProps<SVGSVGElement>) {
  return (
    <Svg {...props} strokeWidth="1.4">
      <path d="M2.5 4.5h11M6 4.5V3h4v1.5M4 4.5l.6 8.5h6.8l.6-8.5M6.8 7v3.5M9.2 7v3.5" />
    </Svg>
  );
}

/** A star: filled when `on`. */
export function IconStar({ on, ...props }: SVGProps<SVGSVGElement> & { on: boolean }) {
  return (
    <Svg {...props} fill={on ? "currentColor" : "none"} strokeWidth="1.4">
      <path d="M8 2l1.85 3.75 4.15.6-3 2.93.7 4.12L8 11.45 4.3 13.4l.7-4.12-3-2.93 4.15-.6z" />
    </Svg>
  );
}
