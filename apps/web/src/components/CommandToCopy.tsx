import { Button } from "../ui";
import "../setup.css";

/** A command to run in a terminal, with a Copy button. */
export function CommandToCopy({ command, onCopy }: { command: string; onCopy: () => void }) {
  return (
    <div className="setup-command">
      <code>{command}</code>
      <Button size="sm" onClick={onCopy}>
        Copy
      </Button>
    </div>
  );
}
