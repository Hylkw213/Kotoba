/** Pure decision logic behind "chapter browsing" — the flag that stops
 * `PlayerContext.syncChapterForChunk` from snapping `currentChapterId`
 * back to whatever chapter is actually playing.
 *
 * Without this, a user who clicks a sidebar chapter to *browse* it (per
 * `Reader.tsx`) while playback continues elsewhere gets immediately
 * bounced back to the playing chapter: `syncChapterForChunk` runs on every
 * chunk transition (via the Highlighter's `onUpdate`), unconditionally.
 * `browsing` suppresses that natural-playback sync until the user does
 * something that means "yes, actually take me to where the audio is" —
 * an explicit seek, a chapter-nav button/shortcut, or starting playback
 * from a stopped state.
 *
 * Framework-free and stateless (a reducer, not a class) so it's a plain
 * Vitest target — see `chapterBrowsing.test.ts`. `PlayerContext` is the
 * only caller; it holds the actual `browsing` boolean in a ref (no need
 * for it to be reactive zustand state — nothing renders differently based
 * on it, it only gates whether `setCurrentChapter` gets called).
 */

export type ChapterBrowsingEvent =
  /** The sidebar set `chapterId` explicitly (Reader.tsx). */
  | { type: "sidebarClick"; clickedChapterId: string; playingChapterId: string | null }
  /** Any explicit navigation the user took to actually go somewhere:
   * `seekToSentence`/`seekRelativeSentence`, chapter prev/next
   * (buttons or Shift+Arrow keyboard shortcut). */
  | { type: "explicitNav" }
  /** Starting playback (`play()`/`toggle()`) from a stopped state. */
  | { type: "playFromStopped" };

/** The next `browsing` value given the current one and an event. A
 * natural-playback chunk transition is deliberately NOT one of these
 * events — it only *reads* `browsing` (see `shouldSyncChapterOnPlayback`),
 * it never changes it. */
export function nextBrowsingState(_current: boolean, event: ChapterBrowsingEvent): boolean {
  switch (event.type) {
    case "sidebarClick":
      return event.clickedChapterId !== event.playingChapterId;
    case "explicitNav":
    case "playFromStopped":
      return false;
  }
}

/** Whether `syncChapterForChunk`'s natural-playback sync is allowed to
 * move `currentChapterId` right now — suppressed while browsing. */
export function shouldSyncChapterOnPlayback(browsing: boolean): boolean {
  return !browsing;
}

/** The chapter Shift+Arrow ("chapter nav", `PlayerContext.chapterNav`)
 * should jump to, or `null` if there isn't one -- i.e. `dir` runs off
 * either end of `chapters`, which is a no-op (see `chapterNav`'s
 * docstring): it must never move the browsed-but-not-playing chapter
 * further away, and must never pause/stop anything.
 *
 * Deliberately relative to `playingChapterId` (the chapter of the chunk
 * actually playing, or being resumed into if idle at a restored position
 * -- never the sidebar-*browsed* chapter, which is `currentChapterId` in
 * the reader store while `browsing` is true). Before this existed,
 * `chapterNav` used `currentChapterId` directly: browsing to the last
 * chapter while chapter 1 played, then pressing Shift+ArrowRight, walked
 * off the end of `chapters` from chapter 3 (not from the playing chapter
 * 1) and silently did nothing useful -- worse, the resulting seek-to-
 * nothing left playback paused. Nav from the *playing* chapter fixes both:
 * from chapter 1 it lands on chapter 2 (a real next chapter), and running
 * off either end of the actually-playing chapter is a genuine no-op.
 *
 * `playingChapterId` of `null` (nothing resolved yet) falls back to
 * `chapters[0]`, matching the pre-existing fallback for "no current
 * chapter known". */
export function nextChapterIdForNav<C extends { id: string }>(
  chapters: readonly C[],
  playingChapterId: string | null,
  dir: 1 | -1,
): string | null {
  if (chapters.length === 0) return null;
  const curId = playingChapterId ?? chapters[0].id;
  const idx = chapters.findIndex((c) => c.id === curId);
  const baseIdx = idx === -1 ? 0 : idx;
  const next = chapters[baseIdx + dir];
  return next ? next.id : null;
}
