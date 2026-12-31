import { getDesktopBridge, type SetupStatus } from "../lib/desktop";
import { isOpening, isVoiceComing, setupPercent, useSetupStore } from "../store/setup";
import { Button, Notice } from "../ui";
import { CommandToCopy } from "./CommandToCopy";
import { ErrorDetails } from "./ErrorDetails";
import "../setup.css";

/** At the top of a page: what Kotoba is still getting after an install or an
 * update (ADR 58). Books can be read meanwhile, so it never covers anything.
 * Not in a book: there the player says it, to who presses play. */
export function SetupNotice() {
  const status = useSetupStore((s) => s.status);
  const hidden = useSetupStore((s) => s.hidden);
  const hide = useSetupStore((s) => s.hide);
  if (!status || status.blocking) return null;
  const act = (id: string, payload?: string) => getDesktopBridge()?.setup?.action(id, payload);
  const programs = status.programs;
  const voiceFailed = isVoiceComing(status) && status.phase === "error";
  const step = isOpening(status) && status.phase === "progress" ? "opening" : isVoiceComing(status) && !voiceFailed ? "voice" : null;
  const showStep = step && !hidden.has(step);
  const showPrograms = programs && !hidden.has(programs.text);
  if (!showStep && !voiceFailed && !showPrograms) return null;

  return (
    <div className="status-banner setup-notice">
      {showStep && (
        <Notice status="busy" title={status.detail || undefined} dismissLabel="Hide this" onDismiss={() => hide(step)}>
          {step === "opening" ? openingText(status) : voiceText(status)}
        </Notice>
      )}
      {voiceFailed && (
        <Notice role="status" status="error" action={<Button size="sm" onClick={() => act("retry")}>Retry</Button>}>
          {status.retrying
            ? `The voice couldn’t be downloaded: ${lower(status.text)}. Kotoba tries again by itself. You can read your books meanwhile.`
            : `The voice couldn’t be downloaded, but you can read your books. ${status.advice ?? status.text ?? ""}`}
          <ErrorDetails details={status.details} />
        </Notice>
      )}
      {showPrograms && (
        <Notice role="status" status="error" dismissLabel="Hide this" onDismiss={() => hide(programs.text)}>
          {programs.text}. {programs.detail}
          {programs.command && <CommandToCopy command={programs.command} onCopy={() => act("copy", programs.command)} />}
        </Notice>
      )}
    </div>
  );
}

/** "45%, about 2 min left", as far as it is known. */
function howFar(status: SetupStatus): string {
  const pct = setupPercent(status);
  const left = status.detail?.split(" · ").find((part) => part.endsWith(" left"));
  return pct == null ? "" : `, ${pct}%${left ? `, ${left}` : ""}`;
}

function openingText(status: SetupStatus): string {
  return `${status.returning ? "Finishing the update" : "Getting Kotoba ready to open books"}${howFar(status)}.`;
}

function voiceText(status: SetupStatus): string {
  return `${status.returning ? "Updating the voice" : "Downloading the voice that reads aloud"}${howFar(status)}. You can read your books meanwhile.`;
}

const lower = (text = "it failed") => text.charAt(0).toLowerCase() + text.slice(1);
