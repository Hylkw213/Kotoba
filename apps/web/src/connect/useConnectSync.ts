/** Keeps `useConnectStore` current (GET once, then SSE `now_playing` and
 * `phone_remote`) and runs the `desktop_command` events the phone sends. Mounted
 * once, by `PlayerProvider`. */

import { useEffect } from "react";
import { getPhoneNowPlaying, getPhoneRemoteStatus } from "../api/client";
import { globalEventsUrl, subscribeToEvents } from "../api/sse";
import type { ConnectCommand, NowPlaying, PhoneRemoteStatus } from "../api/types";
import { useAudioStore } from "../store/audio";
import { isActivePlaybackState } from "../player/playerRuntime";
import type { PlayerRuntime } from "../player/playerRuntime";
import { executeDesktopCommand } from "./commands";
import { useConnectStore } from "./connectStore";

export function useConnectSync(rt: PlayerRuntime): void {
  useEffect(() => {
    if (typeof EventSource === "undefined") return;
    let cancelled = false;
    let gotPhoneEvent = false;
    let gotRemoteEvent = false;
    const store = useConnectStore.getState();
    // Remember when this computer last started playing (last-active device).
    const wasPlaying = (st: { playbackState: Parameters<typeof isActivePlaybackState>[0] }) => isActivePlaybackState(st.playbackState);
    if (wasPlaying(useAudioStore.getState())) store.noteDesktopPlaying();
    const unsubAudio = useAudioStore.subscribe((st, prev) => {
      if (wasPlaying(st) && !wasPlaying(prev)) store.noteDesktopPlaying();
    });
    const sub = subscribeToEvents(globalEventsUrl(), {
      now_playing: (state: NowPlaying | null) => {
        gotPhoneEvent = true;
        store.setPhone(state);
      },
      phone_remote: (status: PhoneRemoteStatus) => {
        gotRemoteEvent = true;
        store.setRemote({ connected: !!status?.connected, device_name: status?.device_name ?? null });
      },
      desktop_command: (cmd: ConnectCommand) => {
        if (cmd && typeof cmd.action === "string") void executeDesktopCommand(rt, cmd);
      },
    });
    // An SSE event that raced a GET is newer than the GET's answer.
    getPhoneNowPlaying()
      .then((s) => {
        if (!cancelled && !gotPhoneEvent) store.setPhone(s);
      })
      .catch(() => {});
    getPhoneRemoteStatus()
      .then((s) => {
        if (!cancelled && !gotRemoteEvent) store.setRemote({ connected: !!s?.connected, device_name: s?.device_name ?? null });
      })
      .catch(() => {});
    return () => {
      cancelled = true;
      unsubAudio();
      sub.close();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
}
