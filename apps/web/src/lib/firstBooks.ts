import { useEffect, useState } from "react";

/** About the smallest a book on the library page gets, with its title. */
const CARD = { width: 120, height: 200 };
let painted = false;

/** How many books to draw. The window opens on those that fit in it, and the
 * ones further down follow right after: with a big library they are most of
 * what the first page takes (ADR 0057). Everything from then on. */
export function useFirstBooks(): number {
  const [all, setAll] = useState(painted);
  useEffect(() => {
    if (all) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    // Once the first ones are painted: a frame, and what comes after it.
    const frame = requestAnimationFrame(() => {
      timer = setTimeout(() => {
        painted = true;
        setAll(true);
      }, 0);
    });
    return () => {
      cancelAnimationFrame(frame);
      clearTimeout(timer);
    };
  }, [all]);
  return all ? Infinity : Math.ceil(window.innerWidth / CARD.width) * Math.ceil(window.innerHeight / CARD.height);
}
