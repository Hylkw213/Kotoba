import { useEffect, useMemo, useState } from "react";
import { nextBook } from "../lib/nextBook";
import { usePlayer } from "../player/PlayerContext";
import { bookEnded } from "../player/playerRuntime";
import { useAudioStore } from "../store/audio";
import { useReaderStore } from "../store/reader";
import { useReadNextStore } from "../store/readNext";
import { Toast } from "./Toast";

/** Offers the next book once the one that plays has ended. It stays until it
 * is answered: whoever was listening may not be looking. Nothing starts by
 * itself. */
export function NextBookToast() {
  const player = usePlayer();
  const ended = useAudioStore((s) => s.playbackState === "ended" && bookEnded());
  const current = useReaderStore((s) => s.currentDoc);
  const documents = useReaderStore((s) => s.documents);
  const readNext = useReadNextStore((s) => s.ids);
  const [closed, setClosed] = useState(false);
  const docId = current?.id;
  useEffect(() => setClosed(false), [ended, docId]);

  const next = ended && !closed && current ? nextBook(documents, readNext, current) : null;
  const nextId = next?.id;
  const title = next?.title;
  const toast = useMemo(
    () =>
      nextId ? { text: `Next: ${title}`, action: { label: "Play", onClick: () => void player.openAndPlay(nextId) } } : null,
    [nextId, title, player],
  );
  return <Toast toast={toast} onClose={() => setClosed(true)} durationMs={null} />;
}
