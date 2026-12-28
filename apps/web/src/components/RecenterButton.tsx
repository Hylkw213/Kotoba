import { useEffect, useMemo, useState } from "react";
import type { DocumentText } from "../api/types";
import { useAudioStore } from "../store/audio";
import { useReaderStore } from "../store/reader";
import { usePlayer } from "../player/PlayerContext";
import { IconArrowDown16, IconArrowUp16, IconNowPlaying } from "../ui/icons";
import { Button } from "../ui";

/** Matches the exit transition in `.recenter-btn` (styles/recenterButton.css). */
const EXIT_MS = 160;

/** Where the current sentence is relative to what's on screen. */
type Where = "above" | "below" | "unknown";

/** Floating "Back to current" pill (matches the phone app). Its icon points
 * toward the sentence being read: up or down when it's scrolled out of view
 * or in an earlier or later chapter, a now-playing mark otherwise. Shown when the
 * reader isn't following playback (manual scroll) while a sentence is
 * current, or when browsing a chapter other than the one being read; hidden
 * while following with the current sentence on screen. */
export function RecenterButton({ text, chapterId }: { text: DocumentText; chapterId: string | undefined }) {
  const player = usePlayer();
  const following = useReaderStore((s) => s.followingPlayback);
  const setFollowing = useReaderStore((s) => s.setFollowingPlayback);
  const currentSentenceId = useAudioStore((s) => s.currentSentenceId);

  const chapterForSentence = useMemo(() => {
    const map = new Map<string, string>();
    for (const b of text.blocks) for (const s of b.sentences) map.set(s.id, b.chapter_id);
    return map;
  }, [text]);
  const playingChapter = currentSentenceId ? chapterForSentence.get(currentSentenceId) : undefined;
  const browsingElsewhere = !!playingChapter && !!chapterId && playingChapter !== chapterId;

  // Browsing another chapter: the playing one is earlier or later in the book.
  const chapterWhere = useMemo<Where>(() => {
    if (!browsingElsewhere) return "unknown";
    const order: string[] = [];
    for (const b of text.blocks) if (order[order.length - 1] !== b.chapter_id) order.push(b.chapter_id);
    const playing = order.indexOf(playingChapter!);
    const shown = order.indexOf(chapterId!);
    if (playing < 0 || shown < 0) return "unknown";
    return playing < shown ? "above" : "below";
  }, [text, browsingElsewhere, playingChapter, chapterId]);

  // Is the current sentence on screen? Only matters while following.
  const [inView, setInView] = useState(true);
  const [scrollWhere, setScrollWhere] = useState<Where>("unknown");
  useEffect(() => {
    if (!currentSentenceId) {
      setInView(true);
      return;
    }
    function check() {
      // Looked up each time: Text and Pages each have their own.
      const wrap = document.querySelector<HTMLElement>(".reader-column-wrap");
      const el = document.querySelector<HTMLElement>(`[data-sentence-id="${currentSentenceId}"]`);
      if (!el || !wrap) {
        setInView(false);
        setScrollWhere("unknown");
        return;
      }
      const r = el.getBoundingClientRect();
      const w = wrap.getBoundingClientRect();
      setInView(r.bottom > w.top && r.top < w.bottom);
      setScrollWhere(r.bottom <= w.top ? "above" : r.top >= w.bottom ? "below" : "unknown");
    }
    check();
    // `capture`: scroll events don't bubble.
    const opts = { capture: true, passive: true };
    document.addEventListener("scroll", check, opts);
    return () => document.removeEventListener("scroll", check, opts);
  }, [currentSentenceId, chapterId, following]);

  // Another chapter on screen means the sentence isn't (`inView` false).
  const wanted = !!currentSentenceId && (!following || !inView);

  // Keep mounted for the exit transition.
  const [mounted, setMounted] = useState(wanted);
  const [visible, setVisible] = useState(false);
  useEffect(() => {
    if (wanted) {
      setMounted(true);
      const raf = requestAnimationFrame(() => setVisible(true));
      return () => cancelAnimationFrame(raf);
    }
    setVisible(false);
    const t = setTimeout(() => setMounted(false), EXIT_MS);
    return () => clearTimeout(t);
  }, [wanted]);

  // The sentence's own place on screen when it has one (the text view shows
  // the whole book), else the order of the chapters.
  const where = scrollWhere !== "unknown" || !browsingElsewhere ? scrollWhere : chapterWhere;

  if (!mounted) return null;
  return (
    <Button variant="play" pill floating
      className={`recenter-btn${visible ? " is-visible" : ""}`}
      data-where={where}
      aria-label="Back to current position"
      onClick={() => {
        setFollowing(true);
        player.recenter();
      }}
    >
      {where === "above" ? (
        <IconArrowUp16 className="recenter-icon" />
      ) : where === "below" ? (
        <IconArrowDown16 className="recenter-icon" />
      ) : (
        <IconNowPlaying className="recenter-icon" />
      )}
      <span>Back to current</span>
    </Button>
  );
}
