/** Moving playback between this computer and the phone
 * (docs/kotoba-connect.md, rules 2 and 3). */

import { ApiError, postPhoneCommand } from "../api/client";
import { pause } from "../player/playerActions";
import type { PlayerRuntime } from "../player/playerRuntime";
import { useConnectStore } from "./connectStore";
import { openAt } from "./commands";
import { buildDesktopState } from "./desktopState";

const PHONE_PAUSE_WAIT_MS = 1500;

/** The phone's newest report once it has paused (so the spot is where it
 * actually stopped, not where its last heartbeat said). Gives up after a
 * moment and uses whatever we have. */
function waitForPhoneReport(since: number): Promise<void> {
  return new Promise((resolve) => {
    const done = () => {
      clearTimeout(timer);
      unsub();
      resolve();
    };
    const unsub = useConnectStore.subscribe((s) => {
      if (s.phone && s.phone.receivedAt > since && !s.phone.state.playing) done();
    });
    const timer = setTimeout(done, PHONE_PAUSE_WAIT_MS);
  });
}

/** "Play here" / pick "This computer": pause the phone, then load its book at
 * its spot here and play. Resolves false when the phone has nothing loaded. */
export async function transferHere(rt: PlayerRuntime): Promise<boolean> {
  const first = useConnectStore.getState().phone?.state;
  if (!first?.doc_id) return false;
  if (first.playing) {
    const since = Date.now();
    try {
      await postPhoneCommand({ action: "pause" });
      await waitForPhoneReport(since);
    } catch {
      // Phone unreachable: carry on from its last known spot.
    }
  }
  const phone = useConnectStore.getState().phone?.state ?? first;
  return openAt(rt, {
    docId: phone.doc_id!,
    sentenceId: phone.sentence_id,
    offsetS: phone.offset_s,
    autoplay: true,
  });
}

export type TransferResult = "ok" | "not_connected" | "nothing_loaded" | "error";

/** Pick the phone: pause here, tell it to open this book at this spot and play.
 * This player stays loaded (paused) so the phone's bar still shows the session. */
export async function transferToPhone(rt: PlayerRuntime): Promise<TransferResult> {
  if (!buildDesktopState(rt)) return "nothing_loaded";
  if (!useConnectStore.getState().remote.connected) return "not_connected";
  pause(rt); // also saves the exact spot
  const spot = buildDesktopState(rt);
  if (!spot) return "nothing_loaded";
  try {
    await postPhoneCommand({
      action: "open",
      doc_id: spot.doc_id,
      sentence_id: spot.sentence_id,
      offset_s: spot.offset_s,
      autoplay: true,
    });
    return "ok";
  } catch (err) {
    return err instanceof ApiError && err.status === 409 ? "not_connected" : "error";
  }
}
