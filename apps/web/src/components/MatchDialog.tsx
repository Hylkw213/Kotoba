/** Corrects which sentences of the reference edition belong to a sentence. */

import { useEffect, useMemo, useState } from "react";
import * as api from "../api/client";
import { fixMatch } from "../api/learning";
import type { DocumentText } from "../api/types";
import { sentencePlace } from "../lib/learning";
import { useAsyncAction } from "../lib/useAsyncAction";
import { useLearningStore } from "../store/learning";
import { useReaderStore } from "../store/reader";
import { Button, Checkbox, ErrorText, Hint, Modal, ModalFooter } from "../ui";

const AROUND = 6;
const MORE = 15;

/** Every sentence of a book in order. */
function sentences(text: DocumentText): { id: string; text: string }[] {
  return text.blocks.flatMap((b) =>
    b.sentences.map((s) => ({ id: s.id, text: b.text.slice(s.char_start - b.char_start, s.char_end - b.char_start) })),
  );
}

export function MatchDialog({ sentenceIds }: { sentenceIds: string[] }) {
  const docId = useLearningStore((s) => s.docId)!;
  const refId = useLearningStore((s) => s.reference?.reference_document_id);
  const matches = useLearningStore((s) => s.matches);
  const text = useReaderStore((s) => s.text);
  const close = () => useLearningStore.getState().setDialog(null);
  const [theirs, setTheirs] = useState<{ id: string; text: string }[] | null>(null);
  const [failed, setFailed] = useState(false);
  const now = useMemo(() => [...new Set(sentenceIds.flatMap((id) => matches.get(id)?.[1] ?? []))], [sentenceIds, matches]);
  const [chosen, setChosen] = useState<Set<string>>(() => new Set(now));
  const [extra, setExtra] = useState({ before: 0, after: 0 });
  const save = useAsyncAction();

  useEffect(() => {
    if (refId) api.getDocumentText(refId).then((t) => setTheirs(sentences(t)), () => setFailed(true));
  }, [refId]);

  // Without a match: around the match of the nearest sentence before it.
  const range = useMemo(() => {
    if (!theirs || !text) return null;
    const at = new Map(theirs.map((s, i) => [s.id, i]));
    let places = now.map((id) => at.get(id)).filter((i) => i !== undefined);
    if (places.length === 0) {
      const own = sentences(text).map((s) => s.id);
      for (let i = own.indexOf(sentenceIds[0]); i >= 0 && places.length === 0; i--) {
        places = (matches.get(own[i])?.[1] ?? []).map((id) => at.get(id)).filter((n) => n !== undefined);
      }
    }
    return places.length ? { from: Math.min(...places), to: Math.max(...places) } : { from: 0, to: 0 };
  }, [theirs, text, now, matches, sentenceIds]);

  const from = range ? Math.max(0, range.from - AROUND - extra.before) : 0;
  const to = range && theirs ? Math.min(theirs.length, range.to + AROUND + 1 + extra.after) : 0;

  return (
    <Modal title="Correct the translation" className="match-dialog" onClose={close}>
      <div className="edition-body">
        <blockquote className="bookmark-quote" dir="auto">{text && sentenceIds.map((id) => sentencePlace(text, id)?.text).join(" ")}</blockquote>
        <Hint>Tick what belongs to it, or nothing when the other edition leaves it out.</Hint>
        {failed && <ErrorText>The other edition couldn't be loaded.</ErrorText>}
        {theirs && range && (
          <div className="match-sentences">
            {from > 0 && (
              <Button size="sm" onClick={() => setExtra((x) => ({ ...x, before: x.before + MORE }))}>
                Earlier
              </Button>
            )}
            {theirs.slice(from, to).map((s) => (
              <label key={s.id} className="match-sentence">
                <Checkbox
                  checked={chosen.has(s.id)}
                  onChange={(on) =>
                    setChosen((c) => {
                      const next = new Set(c);
                      if (on) next.add(s.id);
                      else next.delete(s.id);
                      return next;
                    })
                  }
                />
                <span dir="auto">{s.text}</span>
              </label>
            ))}
            {to < theirs.length && (
              <Button size="sm" onClick={() => setExtra((x) => ({ ...x, after: x.after + MORE }))}>
                Later
              </Button>
            )}
          </div>
        )}
        {save.error && <ErrorText>{save.error}</ErrorText>}
      </div>
      <ModalFooter>
        <Button onClick={close}>Cancel</Button>
        <Button
          variant="primary"
          disabled={!theirs || save.pending}
          onClick={() => void save.run(() => fixMatch(docId, sentenceIds, [...chosen])).then((ok) => ok && close())}
        >
          Save
        </Button>
      </ModalFooter>
    </Modal>
  );
}
