/** How fast a book in Learning is read, from word by word to fast: in the
 * speed popover and the learning menu. Remembered per language. */

import { usePlayer } from "../player/PlayerContext";
import { exactTimes, PACE_ORDER, PACES, type Pace } from "../player/pacing";
import { useAudioStore } from "../store/audio";
import { currentPace, useLearningStore } from "../store/learning";
import { Hint, SegmentedControl } from "../ui";

export function PaceChoice() {
  const player = usePlayer();
  const language = useLearningStore((s) => s.language);
  const pace = useLearningStore(currentPace);
  const chunkId = useAudioStore((s) => s.currentChunkId);
  if (!language) return null;
  const times = chunkId ? player.timingSourceForChunk(chunkId) : undefined;
  const guessed = times !== undefined && !exactTimes(times) && PACES[pace].stops !== null;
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
      <Hint>
        {guessed ? "Kotoba doesn't know when each word is said here, so it can't stop between them. It reads slower instead." : PACES[pace].hint}
      </Hint>
    </div>
  );
}
