import { useLearningStore } from "../store/learning";
import { Button, Notice } from "../ui";

/** In a book to learn from that hasn't been read aloud yet: what a click does
 * now, and the way to look words up without listening. */
export function StartHint() {
  const shown = useLearningStore((s) => s.language !== null && s.prefs.lookUp && !s.began);
  if (!shown) return null;
  return (
    <Notice
      className="start-hint"
      role="status"
      action={<Button size="sm" onClick={() => useLearningStore.getState().begin()}>Look up words instead</Button>}
    >
      Click where you want to start listening
    </Notice>
  );
}
