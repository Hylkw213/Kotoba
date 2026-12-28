import { useState } from "react";
import { DAMAGED_TEXT, damagedTextDismissed, dismissDamagedText } from "../lib/damagedText";
import { Notice } from "../ui";

/** Above a book whose text is a bad scan, until it is dismissed. */
export function DamagedTextNotice({ docId }: { docId: string }) {
  const [dismissed, setDismissed] = useState(() => damagedTextDismissed(docId));
  if (dismissed) return null;
  return (
    <Notice
      className="damaged-text-notice"
      role="status"
      onDismiss={() => {
        dismissDamagedText(docId);
        setDismissed(true);
      }}
    >
      {DAMAGED_TEXT}
    </Notice>
  );
}
