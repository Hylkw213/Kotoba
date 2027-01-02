import { useState } from "react";
import { RECORDING } from "../lib/recording";
import { useAsyncAction } from "../lib/useAsyncAction";
import { navigateToDoc } from "../lib/navigate";
import type { Document } from "../api/types";
import { useRecording, useRecordingsStore } from "../store/recordings";
import { Button, EmptyState, Notice } from "../ui";

/** Instead of the text of a book that was to be made from its audio, when that
 * went wrong. */
export function RecordingFailed({ doc }: { doc: Document }) {
  const action = useAsyncAction();
  const error = useRecording(doc.id)?.error ?? doc.error ?? "unknown error";
  return (
    <EmptyState
      center
      role="alert"
      title="No text could be made from this audiobook"
      action={
        <Button
          variant="primary"
          disabled={action.pending}
          onClick={() => void action.run(() => useRecordingsStore.getState().retry(doc.id))}
        >
          Try again
        </Button>
      }
    >
      {action.error ?? error}
    </EmptyState>
  );
}

/** Above the text while the audiobook of this book is listened to, or when
 * that went wrong. */
export function RecordingNotice({ doc }: { doc: Document }) {
  const recording = useRecording(doc.id);
  const [hidden, setHidden] = useState<string | null>(null);
  const action = useAsyncAction();
  if (!recording || recording.status === "ready" || hidden === recording.status) return null;
  const hide = () => setHidden(recording.status);
  const store = useRecordingsStore.getState();
  if (recording.error) {
    const other = recording.match != null && !recording.own_text;
    return (
      <Notice
        status="error"
        role="alert"
        onDismiss={hide}
        action={
          <Button
            size="sm"
            disabled={action.pending}
            onClick={() =>
              void action.run(async () => {
                if (other) navigateToDoc((await store.move(doc.id, null)).id);
                else await store.retry(doc.id);
              })
            }
          >
            {other ? "Make it a book of its own" : "Try again"}
          </Button>
        }
      >
        {`The audiobook can't be used here. ${action.error ?? recording.error}`}
      </Notice>
    );
  }
  const pct = recording.pct == null ? "" : ` (${Math.round(recording.pct)}%)`;
  return (
    <Notice status="busy" role="status" onDismiss={hide}>
      {recording.status === "waiting"
        ? doc.engine_id === RECORDING && doc.status === "ready"
          ? "Kotoba has listened to the start of this audiobook. It goes on soon, after another one."
          : "The audiobook is next in line: Kotoba listens to the start of another one first."
        : recording.status === "matching"
          ? `The audiobook is almost ready${pct}.`
        : recording.stage === "downloading"
          ? `Kotoba is downloading what it needs to listen to your audiobook${pct}. That is only once.`
          : doc.engine_id === RECORDING
            ? recording.own_text
              ? `Kotoba is listening to this audiobook${pct}. More of its text comes in by itself.`
              : `Kotoba is listening to this audiobook${pct}. What it has heard can be played already.`
            : recording.used
              ? `Kotoba is listening to the audiobook${pct}. You can go back to the narrator in the voice panel.`
              : `Kotoba is listening to the audiobook${pct}. This book goes on in the narrator's voice by itself.`}
    </Notice>
  );
}
