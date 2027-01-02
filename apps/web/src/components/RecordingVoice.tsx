import { useState } from "react";
import { formatDuration } from "../lib/format";
import { navigateToDoc } from "../lib/navigate";
import { RECORDING, recordingProgress } from "../lib/recording";
import { useAsyncAction } from "../lib/useAsyncAction";
import { useReaderStore } from "../store/reader";
import { breaksOff, narratorName, useRecording, useRecordingsStore } from "../store/recordings";
import { Button, ButtonRow, ErrorText, FilePicker, Hint, InlineConfirm, Modal } from "../ui";
import { AddAudiobookDialog, AUDIO_ACCEPT } from "./AddAudiobookDialog";
import { BookPicker } from "./BookPicker";
import { VoiceGroup, VoiceRow } from "./EngineVoicePicker";

/** In the voice panel: the audiobook of the open book, as a voice like any
 * other, and what can be done with it; or the button to add one. */
export function RecordingVoice({ docId, selected, onChoose }: {
  docId: string;
  selected: boolean;
  onChoose: (engineId: string, voiceId: string) => void;
}) {
  const recording = useRecording(docId);
  const byDoc = useRecordingsStore((s) => s.byDoc);
  const documents = useReaderStore((s) => s.documents);
  const [files, setFiles] = useState<File[] | null>(null);
  const [asking, setAsking] = useState<"remove" | "book" | null>(null);
  const action = useAsyncAction();
  const store = useRecordingsStore.getState();
  const pick = (
    <FilePicker
      size="sm"
      multiple
      accept={AUDIO_ACCEPT}
      onChange={(e) => {
        const chosen = [...(e.target.files ?? [])];
        e.target.value = "";
        if (chosen.length > 0) setFiles(chosen);
      }}
    >
      {recording ? "Replace…" : "Add an audiobook…"}
    </FilePicker>
  );
  const move = (to: string | null) =>
    void action.run(async () => {
      const doc = await store.move(docId, to);
      setAsking(null);
      navigateToDoc(doc.id);
    });

  return (
    <VoiceGroup title="Audiobook">
      {recording ? (
        <>
          <VoiceRow
            voice={{ id: recording.voice_id, name: narratorName(recording) }}
            about={recordingProgress(recording) ?? formatDuration(recording.duration_s)}
            selected={selected}
            state={recording.match && !recording.error ? "ready" : "waiting"}
            hasPreview={false}
            previewing={false}
            onTogglePreview={() => {}}
            onChoose={() => onChoose(RECORDING, recording.voice_id)}
          />
          {recording.error && <ErrorText>{recording.error}</ErrorText>}
          {recording.stated_s != null && <ErrorText>{breaksOff(recording)}</ErrorText>}
          {asking === "remove" ? (
            <InlineConfirm
              layout="block"
              label="Remove the audiobook"
              confirmLabel="Remove"
              cancelLabel="Keep"
              focusCancel
              onConfirm={() =>
                void action.run(async () => {
                  await store.remove(docId);
                  setAsking(null);
                })
              }
              onCancel={() => setAsking(null)}
            >
              <p>
                Remove this audiobook? Kotoba's copy of its files is deleted; the book itself stays and is read by your own voice again.
              </p>
            </InlineConfirm>
          ) : (
            <ButtonRow className="recording-actions">
              {recording.error && (
                <Button size="sm" disabled={action.pending} onClick={() => void action.run(() => store.retry(docId))}>
                  Try again
                </Button>
              )}
              {recording.own_text ? (
                <Button size="sm" onClick={() => setAsking("book")}>I have the ebook…</Button>
              ) : (
                recording.error && (
                  <Button size="sm" disabled={action.pending} onClick={() => move(null)}>Make it a book of its own</Button>
                )
              )}
              {!recording.own_text && pick}
              {!recording.own_text && <Button size="sm" variant="danger" onClick={() => setAsking("remove")}>Remove</Button>}
            </ButtonRow>
          )}
        </>
      ) : (
        <>
          <Hint>Do you have this book read by a person? Kotoba plays it along with the text.</Hint>
          <ButtonRow className="recording-actions">{pick}</ButtonRow>
        </>
      )}
      {action.error && <ErrorText>{action.error}</ErrorText>}
      {files && <AddAudiobookDialog chosen={files} docId={docId} onClose={() => setFiles(null)} />}
      {asking === "book" && (
        <Modal title="I have the ebook" className="add-books-dialog" onClose={() => setAsking(null)}>
          <div className="add-books">
            <BookPicker
              title="Which book is this?"
              books={documents.filter((d) => d.status === "ready" && !byDoc[d.id])}
              empty="Add the ebook to your library first. Books that have an audiobook already aren't listed."
              onPick={(d) => move(d.id)}
              onBack={() => setAsking(null)}
            />
            <Hint>The audiobook moves to that book. This one stays, with the text Kotoba wrote, until you delete it.</Hint>
            {action.error && <ErrorText>{action.error}</ErrorText>}
          </div>
        </Modal>
      )}
    </VoiceGroup>
  );
}
