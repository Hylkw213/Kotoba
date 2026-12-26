/** How fast a book in Language learning is read, from very slow to fast: in the
 * speed popover and the learning menu. Remembered per language. */

import { PACE_ORDER, PACES, type Pace } from "../player/pacing";
import { currentPace, useLearningStore } from "../store/learning";
import { Hint, SegmentedControl } from "../ui";

export function PaceChoice() {
  const language = useLearningStore((s) => s.language);
  const pace = useLearningStore(currentPace);
  if (!language) return null;
  return (
    <div className="pace-choice">
      <SegmentedControl<Pace>
        size="sm"
        fill
        label="Pace"
        value={pace}
        options={PACE_ORDER.map((p) => ({ value: p, label: PACES[p].label, title: PACES[p].hint }))}
        onChange={(p) => useLearningStore.getState().setPace(language, p)}
      />
      <Hint>{PACES[pace].hint}</Hint>
    </div>
  );
}
