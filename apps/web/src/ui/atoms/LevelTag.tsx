import type { ReactNode } from "react";
import { cx } from "../cx";
import "./LevelTag.css";

export type LevelStep = 1 | 2 | 3 | 4 | 5;

/** How hard something is, over a line in that level's colour: 1 is the
 * easiest. The same line stands under the words in the reader. The text says
 * the level too, so the colour is never the only sign. */
export function LevelTag({ step, className, children }: { step: LevelStep; className?: string; children: ReactNode }) {
  return <span className={cx("ui-level-tag", `ui-level-tag--${step}`, className)}>{children}</span>;
}
