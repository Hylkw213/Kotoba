/** "Add a book to learn with": the two books (`PairForm`), then how matching
 * or translating them is coming along, and into the book. */

import { useEffect, useState } from "react";
import * as learningApi from "../api/learning";
import type { DictionaryChoice, ReferenceState } from "../api/learning";
import { looksWrong } from "../lib/learningPair";
import { languageName, primaryLanguage } from "../lib/language";
import { navigateToDoc } from "../lib/navigate";
import { STAGES, translatedText } from "../lib/referenceStatus";
import { useAsyncAction } from "../lib/useAsyncAction";
import { useReference } from "../lib/useReference";
import { useReaderStore } from "../store/reader";
import { Button, ButtonRow, ErrorText, Hint, Modal, TaskProgress } from "../ui";
import { IconCheck } from "../ui/icons";
import { BookCover } from "./BookPicker";
import { DictionaryOffer } from "./DictionaryOffer";
import { PairForm } from "./PairForm";
import "../learning.css";

function Progress({ reference: r }: { reference: ReferenceState }) {
  const retry = useAsyncAction();
  const into = languageName(r.language);
  if (r.status === "failed") {
    return (
      <>
        <ErrorText>{`The ${into} text couldn't be made: ${r.error ?? "unknown error"}`}</ErrorText>
        {retry.error && <ErrorText>{retry.error}</ErrorText>}
        <Button size="sm" disabled={retry.pending} onClick={() => void retry.run(async () => void (await learningApi.retryReference(r.document_id)))}>
          Try again
        </Button>
      </>
    );
  }
  if (r.status !== "ready") {
    return (
      <>
        <div className="pair-reading">
          <TaskProgress
            fraction={(r.pct ?? 0) / 100}
            indeterminate={r.pct == null}
            label={translatedText(r) ?? (r.stage ? `${STAGES[r.stage]}…` : r.status === "waiting" ? "Next in line…" : "Starting…")}
          />
        </div>
        <Hint>
          {r.kind === "edition"
            ? "This takes a minute or so for a novel. You can start reading: the translation comes in when it is ready."
            : "You can start reading: the translation comes in as it is made, from your place on."}
        </Hint>
      </>
    );
  }
  if (looksWrong(r)) {
    return (
      <ErrorText>
        {`Only ${Math.round(r.covered! * 100)}% of the sentences are in “${r.reference_title ?? "the other book"}”. These don't look like the same book.`}
      </ErrorText>
    );
  }
  return (
    <p className="pair-done">
      <IconCheck />
      {r.kind === "edition" && r.covered != null
        ? `Ready. ${Math.round(r.covered * 100)}% of the sentences have their ${into} next to them.`
        : `Ready, with a machine translation into ${into}.`}
    </p>
  );
}

function Added({ docId, onAnother, onClose }: { docId: string; onAnother: () => void; onClose: () => void }) {
  const doc = useReaderStore((s) => s.documents.find((d) => d.id === docId));
  const [reference] = useReference(docId);
  const [dictionary, setDictionary] = useState<DictionaryChoice | null>(null);
  const language = primaryLanguage(doc?.language);
  useEffect(() => {
    if (language) learningApi.dictionaryFor(language).then(setDictionary, () => {});
  }, [language]);
  if (!doc) return null;
  const wrong = reference && looksWrong(reference);
  return (
    <div className="edition-body">
      <div className="pair-added">
        <BookCover doc={doc} />
        <div className="pair-added-text">
          <p className="edition-title" dir="auto">{doc.title}</p>
          {reference === undefined ? (
            <Hint role="status">Loading…</Hint>
          ) : reference ? (
            <Progress reference={reference} />
          ) : (
            <Hint>It has no translation. You can give it one later, with Translation… in the book's menu.</Hint>
          )}
        </div>
      </div>
      {!wrong && (
        <Hint size="md">
          Click a word in the book to see what it means, or press <kbd>S</kbd> to hear the sentence slowly.
        </Hint>
      )}
      {!wrong && language && dictionary && !dictionary.installed && (
        <DictionaryOffer language={language} dictionary={dictionary} onInstalled={() => setDictionary(null)} />
      )}
      <ButtonRow align="end">
        {!wrong && <Button onClick={onClose}>Close</Button>}
        <Button
          variant={wrong ? "secondary" : "primary"}
          onClick={() => {
            onClose();
            navigateToDoc(docId);
          }}
        >
          Start reading
        </Button>
        {wrong && (
          <Button variant="primary" onClick={onAnother}>
            Choose another translation
          </Button>
        )}
      </ButtonRow>
    </div>
  );
}

export function AddToLearningDialog({ docId, files, onClose, onAdded }: {
  /** The book, when it was chosen already. */
  docId?: string;
  /** Books dropped on the page. */
  files?: File[];
  onClose: () => void;
  /** Once the book is in Learning. */
  onAdded?: () => void;
}) {
  const [added, setAdded] = useState<string | null>(null);
  /** The book whose translation turned out to be another book. */
  const [again, setAgain] = useState(false);
  return (
    <Modal title={added && !again ? "Added to Languages" : "Add a language book"} className="pair-dialog" onClose={onClose}>
      {added && !again ? (
        <Added docId={added} onAnother={() => setAgain(true)} onClose={onClose} />
      ) : (
        <PairForm
          key={added ?? "new"}
          docId={added ?? docId}
          fixed={added !== null}
          files={added ? undefined : files}
          onBack={added ? () => setAgain(false) : undefined}
          onStarted={(id) => {
            setAdded(id);
            setAgain(false);
            onAdded?.();
          }}
        />
      )}
    </Modal>
  );
}
