/** "Translation…": which text stands beside a book -- the same book in a
 * language the user reads, matched sentence by sentence, or a machine
 * translation -- and which chapters were matched with each other. */

import { useEffect, useState } from "react";
import * as learningApi from "../api/learning";
import * as api from "../api/client";
import type { LearningModel, ReferenceState, ReferenceText } from "../api/learning";
import type { Chapter, DocumentText } from "../api/types";
import { sizeText } from "../lib/learning";
import { looksWrong } from "../lib/learningPair";
import { languageName } from "../lib/language";
import { referenceStatusText, STAGES, translatedText } from "../lib/referenceStatus";
import { useAsyncAction } from "../lib/useAsyncAction";
import { useReference } from "../lib/useReference";
import { useReaderStore } from "../store/reader";
import { Button, ButtonRow, ErrorText, Hint, Modal, SectionTitle, Select, TaskProgress } from "../ui";
import { PairForm } from "./PairForm";
import "../learning.css";

/** The other book's chapters to choose from. They are only put in the page
 * when the pointer or the keyboard gets here: 143 chapters with 154 choices
 * each made the dialog slow to open and to scroll. */
function ChapterSelect({ label, value, automatic, choices, disabled, onChange }: {
  label: string;
  value: string;
  automatic: string;
  choices: Chapter[];
  disabled: boolean;
  onChange: (value: string) => void;
}) {
  const [near, setNear] = useState(false);
  const come = () => setNear(true);
  return (
    <Select
      size="sm"
      aria-label={label}
      disabled={disabled}
      value={value}
      onPointerEnter={come}
      onPointerDown={come}
      onFocus={come}
      onChange={(e) => onChange(e.target.value)}
    >
      <option value="auto">{automatic}</option>
      <option value="none">No counterpart</option>
      {(near ? choices : choices.filter((c) => c.id === value)).map((c) => (
        <option key={c.id} value={c.id}>
          {c.title}
        </option>
      ))}
    </Select>
  );
}

function ChapterMatches({ docId, reference }: { docId: string; reference: ReferenceState }) {
  const [data, setData] = useState<{ ours: DocumentText; theirs: DocumentText; map: ReferenceText } | null>(null);
  const save = useAsyncAction();
  const refId = reference.reference_document_id!;
  useEffect(() => {
    let alive = true;
    // The reader has the open book's text already.
    const { text, textPartial, currentDoc } = useReaderStore.getState();
    const own = text && !textPartial && currentDoc?.id === docId ? text : api.getDocumentText(docId);
    Promise.all([own, api.getDocumentText(refId), learningApi.getReferenceText(docId)]).then(
      ([ours, theirs, map]) => alive && setData({ ours, theirs, map }),
      () => {},
    );
    return () => {
      alive = false;
    };
    // Not again for every step of the translation of what the other book lacks:
    // these are two whole books. New matches come with a new mount.
  }, [docId, refId]);
  if (!data) return <Hint role="status">Loading the chapters…</Hint>;
  const title = new Map(data.theirs.chapters.map((c) => [c.id, c.title]));
  const names = (ids: string[]) => ids.map((id) => title.get(id) ?? id).join(" + ");

  return (
    <>
      <SectionTitle size="label">Chapters</SectionTitle>
      <Hint>Wrong? Choose the right one; the sentences are matched again.</Hint>
      <ul className="edition-chapters">
        {data.ours.chapters.map((c) => {
          const m = data.map.chapters[c.id];
          if (!m) return null;
          const automatic = m.manual ? "Automatic" : m.refs.length ? `Automatic: ${names(m.refs)}` : "Automatic: no counterpart";
          return (
            <li key={c.id}>
              <span className="edition-chapter-title" dir="auto" title={c.title}>
                {c.title}
              </span>
              <ChapterSelect
                label={`Counterpart of ${c.title}`}
                disabled={save.pending}
                value={m.manual ? (m.refs[0] ?? "none") : "auto"}
                automatic={automatic}
                choices={data.theirs.chapters}
                onChange={(v) => {
                  void save.run(
                    async () =>
                      void (await learningApi.setReferenceChapters(docId, { [c.id]: v === "auto" ? null : v === "none" ? [] : [v] })),
                  );
                }}
              />
              <span className="edition-chapter-covered tabular">{m.refs.length ? `${Math.round(m.covered * 100)}%` : "–"}</span>
            </li>
          );
        })}
      </ul>
      {save.error && <ErrorText>{save.error}</ErrorText>}
    </>
  );
}

/** What the other edition doesn't have: translated by the machine, by itself
 * when the translator is downloaded, else when asked for. */
function MissingPassages({ reference, onAsked }: { reference: ReferenceState; onAsked: (r: ReferenceState) => void }) {
  const [translator, setTranslator] = useState<LearningModel | null>(null);
  const ask = useAsyncAction();
  const { stage, error, document_id: docId } = reference;
  useEffect(() => {
    let alive = true;
    learningApi.listLearningModels().then(
      (all) => alive && setTranslator(all.find((m) => m.id === "translator") ?? null),
      () => {},
    );
    return () => {
      alive = false;
    };
  }, [stage]);
  if (stage === "downloading" || stage === "translating") {
    return (
      <>
        <TaskProgress
          fraction={(reference.pct ?? 0) / 100}
          indeterminate={reference.pct == null}
          label={stage === "downloading" ? "Downloading the translator…" : (translatedText(reference) ?? "Translating what the other book doesn't have…")}
        />
        <Hint>You can close this and read on.</Hint>
      </>
    );
  }
  if (!translator || (reference.covered ?? 1) >= 1) return null;
  if (translator.downloaded && !error) {
    return <Hint>Passages the other book doesn't have get a machine translation.</Hint>;
  }
  return (
    <>
      <Hint>
        Some passages aren't in the other book. Kotoba can translate those on this computer; it makes mistakes, and they are marked as
        machine translation.
      </Hint>
      {ask.error && <ErrorText>{ask.error}</ErrorText>}
      <div>
        <Button disabled={ask.pending} onClick={() => void ask.run(async () => onAsked(await learningApi.translateGaps(docId)))}>
          {error ? "Try translating them again" : `Translate them (${sizeText(translator.size_mb)} download)`}
        </Button>
      </div>
    </>
  );
}

export function EditionDialog({ docId, onClose }: { docId: string; onClose: () => void }) {
  const doc = useReaderStore((s) => (s.currentDoc?.id === docId ? s.currentDoc : s.documents.find((d) => d.id === docId)));
  const [reference, setReference] = useReference(docId);
  const [changing, setChanging] = useState(false);
  const action = useAsyncAction();

  if (!doc) return null;
  const busy = reference && (reference.status === "running" || reference.status === "waiting");
  return (
    <Modal title="Translation" className="edition-dialog" onClose={onClose}>
      {reference === undefined ? (
        <div className="edition-body">
          <Hint role="status">Loading…</Hint>
        </div>
      ) : !reference || changing ? (
        <PairForm
          docId={docId}
          fixed
          onBack={reference ? () => setChanging(false) : undefined}
          onStarted={(_, r) => {
            setReference(r);
            setChanging(false);
          }}
        />
      ) : (
        <div className="edition-body">
          <p className="edition-title">
            <bdi>{doc.title}</bdi>
            {doc.language && <Hint as="span"> {languageName(doc.language)}</Hint>}
          </p>
          <p className="edition-status">{referenceStatusText(reference)}</p>
          {busy && (
            <TaskProgress
              fraction={(reference.pct ?? 0) / 100}
              indeterminate={reference.pct == null}
              label={reference.stage ? `${STAGES[reference.stage]}…` : "Waiting…"}
            />
          )}
          {reference.kind === "translation" && busy && (
            <Hint>You can close this and read: the translation appears as it is made, from your place on.</Hint>
          )}
          {reference.error && <ErrorText>{reference.error}</ErrorText>}
          {reference.kind === "edition" && reference.status === "ready" && !looksWrong(reference) && (
            <MissingPassages reference={reference} onAsked={setReference} />
          )}
          {reference.kind === "edition" && reference.status === "ready" && !looksWrong(reference) && (
            <ChapterMatches docId={docId} reference={reference} />
          )}
          {action.error && <ErrorText>{action.error}</ErrorText>}
          <ButtonRow
            align="end"
            start={
              <Button
              variant="danger"
              disabled={action.pending}
              onClick={() =>
                void action.run(async () => {
                  await learningApi.removeReference(docId);
                  setReference(null);
                })
              }
            >
              {busy ? "Stop and remove" : "Remove"}
            </Button>
            }
          >
            {reference.status === "failed" && (
              <Button disabled={action.pending} onClick={() => void action.run(async () => void (await learningApi.retryReference(docId)))}>
                Try again
              </Button>
            )}
            <Button onClick={() => setChanging(true)}>Choose another</Button>
          </ButtonRow>
        </div>
      )}
    </Modal>
  );
}
