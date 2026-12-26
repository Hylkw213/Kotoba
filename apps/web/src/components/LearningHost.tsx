/** The word popup and the learning dialogs. Mounted once by the reader; what
 * they show is kept loaded by `useLearningBook`. */

import { useEffect } from "react";
import { useLearningStore } from "../store/learning";
import { useReaderStore } from "../store/reader";
import { EditionDialog } from "./EditionDialog";
import { MatchDialog } from "./MatchDialog";
import { WordPopover } from "./WordPopover";
import "../learning.css";

export function LearningHost() {
  const docId = useReaderStore((s) => s.currentDoc?.id ?? null);
  const openWord = useLearningStore((s) => s.openWord);
  const dialog = useLearningStore((s) => s.dialog);

  useEffect(() => {
    // Left with the browser's Back: not open again the next time.
    return () => useLearningStore.setState({ openWord: null, dialog: null });
  }, []);

  return (
    <>
      {openWord && <WordPopover key={`${openWord.sentenceId}-${openWord.token[0]}`} open={openWord} />}
      {dialog?.kind === "edition" && dialog.docId === docId && (
        <EditionDialog docId={dialog.docId} onClose={() => useLearningStore.getState().setDialog(null)} />
      )}
      {dialog?.kind === "match" && <MatchDialog sentenceIds={dialog.sentenceIds} />}
    </>
  );
}
