import { useLearningStore } from "../store/learning";
import { Button, Notice } from "../ui";

/** In a book to learn from that hasn't been read aloud yet: what a click does
 * now, and the way to look words up without listening. In any of them: that
 * words can't be looked up, when they could not be had. */
export function StartHint() {
  const shown = useLearningStore((s) => s.language !== null && s.prefs.lookUp && !s.began);
  const failed = useLearningStore((s) => s.language !== null && s.prefs.lookUp && s.wordsFailed.size > 0);
  const asking = useLearningStore((s) => [...s.wordsFailed].every((id) => id in s.words));
  if (failed) {
    return (
      <Notice
      floating
      className="start-hint"
        role="status"
        action={<Button size="sm" disabled={asking} onClick={() => useLearningStore.getState().retryWords()}>{asking ? "Trying…" : "Try again"}</Button>}
      >
        Words can't be looked up right now
      </Notice>
    );
  }
  if (!shown) return null;
  return (
    <Notice
      floating
      className="start-hint"
      role="status"
      action={<Button size="sm" onClick={() => useLearningStore.getState().begin()}>Look up words instead</Button>}
    >
      Click where you want to start listening
    </Notice>
  );
}
