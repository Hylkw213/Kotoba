import { useEffect, useMemo, useState } from "react";
import type { DocumentText } from "../api/types";
import { useAudioStore } from "../store/audio";
import { useReaderStore } from "../store/reader";
import { usePlayer } from "../player/PlayerContext";
import { IconLocate } from "./icons";

const EXIT_MS = 180;

/** Floating "Back to current" pill (matches the phone app). Shown when the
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

  // Is the current sentence on screen? Only matters while following.
  const [inView, setInView] = useState(true);
  useEffect(() => {
    if (!currentSentenceId) {
      setInView(true);
      return;
    }
    function check() {
      // Looked up each time: Text and Pages each have their own.
      const wrap = document.querySelector<HTMLElement>(".reader-column-wrap");
      const el = document.querySelector<HTMLElement>(`[data-sentence-id="${currentSentenceId}"]`);
      if (!el || !wrap) return setInView(false);
      const r = el.getBoundingClientRect();
      const w = wrap.getBoundingClientRect();
      setInView(r.bottom > w.top && r.top < w.bottom);
    }
    check();
    // `capture`: scroll events don't bubble.
    const opts = { capture: true, passive: true };
    document.addEventListener("scroll", check, opts);
    return () => document.removeEventListener("scroll", check, opts);
  }, [currentSentenceId, chapterId, following]);

  const wanted =
    !!currentSentenceId && (browsingElsewhere || !following || !inView);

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

  if (!mounted) return null;
  return (
    <button
      type="button"
      className={`recenter-btn${visible ? " is-visible" : ""}`}
      aria-label="Back to current position"
      onClick={() => {
        setFollowing(true);
        player.recenter();
      }}
    >
      <IconLocate />
      Back to current
    </button>
  );
}
