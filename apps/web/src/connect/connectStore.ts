/** Kotoba Connect state shared by the player (reporter, commands, transfer)
 * and the bars: what the phone last reported, and whether the phone's remote
 * stream is open. Fed by `useConnectSync`; see docs/kotoba-connect.md. */

import { create } from "zustand";
import type { NowPlaying, PhoneRemoteStatus } from "../api/types";

/** A playing state that hasn't been refreshed for this long is treated as
 * gone (the phone reports every ~10 s while playing). */
export const STALE_PLAYING_MS = 30_000;

export interface NowPlayingReceived {
  state: NowPlaying;
  /** `Date.now()` when we received it -- the client's clock, so server clock
   * skew never matters. */
  receivedAt: number;
}

export function isStale(r: NowPlayingReceived, now: number): boolean {
  return r.state.playing && now - r.receivedAt > STALE_PLAYING_MS;
}

interface ConnectState {
  /** The phone's last report (null: nothing loaded there). Staleness is NOT
   * applied here -- use `phoneIsPlaying` / `useNowPlaying`. */
  phone: NowPlayingReceived | null;
  remote: PhoneRemoteStatus;
  /** `Date.now()` of the last phone report with `playing: true` (0: never). */
  phonePlayedAt: number;
  /** `Date.now()` when this computer's player last started playing (0: never). */
  desktopPlayedAt: number;
  noteDesktopPlaying: () => void;
  setPhone: (state: NowPlaying | null) => void;
  setRemote: (status: PhoneRemoteStatus) => void;
}

export const useConnectStore = create<ConnectState>((set) => ({
  phone: null,
  remote: { connected: false, device_name: null },
  phonePlayedAt: 0,
  desktopPlayedAt: 0,
  noteDesktopPlaying: () => set({ desktopPlayedAt: Date.now() }),
  setPhone: (state) =>
    set((s) => {
      if (!state || !state.doc_id) return { phone: null };
      const now = Date.now();
      return { phone: { state, receivedAt: now }, phonePlayedAt: state.playing ? now : s.phonePlayedAt };
    }),
  setRemote: (remote) => set({ remote }),
}));

/** The phone is (as far as we know) playing right now. */
export function phoneIsPlaying(now = Date.now()): boolean {
  const p = useConnectStore.getState().phone;
  return !!p && p.state.playing && !isStale(p, now);
}

/** Display name of the phone: the user-facing name it reports with its
 * now-playing state, then the pairing name, then a generic fallback. */
export function phoneName(phone: NowPlayingReceived | null, remote: PhoneRemoteStatus): string {
  return phone?.state.device_name || remote.device_name || "your phone";
}

export type ActiveDevice = "desktop" | "phone";

/** Where audio is: the device that is playing; with nothing playing, the one
 * that played most recently (Spotify's "Paused on <device>"); if neither ever
 * played here, the one with a book loaded -- this computer first. Both
 * devices pickers and the phone bar use this, so they agree. */
export function activeDevice(o: {
  desktopPlaying: boolean;
  phonePlaying: boolean;
  desktopLoaded: boolean;
  desktopPlayedAt?: number;
  phonePlayedAt?: number;
}): ActiveDevice {
  if (o.desktopPlaying) return "desktop";
  if (o.phonePlaying) return "phone";
  const d = o.desktopPlayedAt ?? 0;
  const p = o.phonePlayedAt ?? 0;
  if (d > 0 || p > 0) return p > d ? "phone" : "desktop";
  return o.desktopLoaded ? "desktop" : "phone";
}

/** Whether the phone's now-playing bar shows: the phone holds a book (the
 * caller checks) and is the active device. After "Play here" it hides; the
 * desktop player's devices button can still send playback back. */
export function showPhoneBar(o: Parameters<typeof activeDevice>[0]): boolean {
  return activeDevice(o) === "phone";
}
