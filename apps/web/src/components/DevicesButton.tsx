import { useEffect, useRef, useState } from "react";
import type { TransferResult } from "../connect/transfer";
import { DevicesGlyph } from "./playerIcons";
import "./nowPlaying.css";

export type DeviceId = "desktop" | "phone";

function Line({ size, className, children }: { size: number; className?: string; children: React.ReactNode }) {
  return (
    <svg
      className={className}
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.6}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      {children}
    </svg>
  );
}

/** A phone, in the player bar's 1.6px stroke style. */
export const PhoneGlyph = ({ size = 16, className }: { size?: number; className?: string }) => (
  <Line size={size} className={className}>
    <rect x="6.5" y="2.5" width="11" height="19" rx="2.4" />
    <path d="M10.5 18.5h3" />
  </Line>
);

const LaptopGlyph = ({ size = 20 }: { size?: number }) => (
  <Line size={size}>
    <rect x="4.5" y="5" width="15" height="10.5" rx="1.6" />
    <path d="M2.5 19h19" />
  </Line>
);

const CheckGlyph = ({ size = 16 }: { size?: number }) => (
  <Line size={size}>
    <path d="m5 12.5 4.5 4.5L19 7.5" />
  </Line>
);

/** Why a transfer didn't happen, as the short inline text under the list. */
export function transferMessage(result: TransferResult | boolean): string | null {
  if (result === true || result === "ok") return null;
  if (result === "not_connected") return "Phone not connected";
  if (result === "nothing_loaded" || result === false) return "Nothing to move yet";
  return "Couldn’t switch devices";
}

/** Spotify-style "Connect to a device" button and popover: "This computer" and
 * the phone, the one playback is on highlighted. Picking the other one moves
 * playback there; failures show as a short line in the popover, never a modal. */
export function DevicesButton({
  current,
  phoneName,
  phoneConnected,
  onPickDesktop,
  onPickPhone,
  playing = true,
  onStopPhone,
  className = "",
  buttonClass = "np-btn",
}: {
  /** Where playback is (or, when idle, would be) right now. */
  current: DeviceId;
  phoneName: string;
  phoneConnected: boolean;
  /** Move playback to this computer. */
  onPickDesktop: () => Promise<TransferResult | boolean>;
  /** Move playback to the phone. */
  onPickPhone: () => Promise<TransferResult | boolean>;
  /** Whether the current device is playing (its hint reads "Playing"/"Paused"). */
  playing?: boolean;
  /** Stop playback on the phone. The "Stop on <phone>" row only shows with it
   * (i.e. when the phone has a book loaded). */
  onStopPhone?: () => void | Promise<void>;
  className?: string;
  /** Class of the trigger button (the host bar's own icon-button style). */
  buttonClass?: string;
}) {
  const [open, setOpen] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!open) return;
    function onPointerDown(e: PointerEvent): void {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) setOpen(false);
    }
    function onKeyDown(e: KeyboardEvent): void {
      if (e.key !== "Escape") return;
      setOpen(false);
      triggerRef.current?.focus();
    }
    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [open]);

  async function pick(id: DeviceId): Promise<void> {
    if (id === current || busy) {
      setOpen(false);
      return;
    }
    setBusy(true);
    setMessage(null);
    try {
      const result = await (id === "desktop" ? onPickDesktop() : onPickPhone());
      const msg = transferMessage(result);
      if (msg) setMessage(msg);
      else setOpen(false);
    } catch {
      setMessage(transferMessage("error"));
    } finally {
      setBusy(false);
    }
  }

  const row = (id: DeviceId, label: string, hint: string) => (
    <button
      type="button"
      role="menuitemradio"
      aria-checked={current === id}
      className={`devices-item${current === id ? " active" : ""}`}
      onClick={() => void pick(id)}
    >
      <span className="devices-item-icon">{id === "desktop" ? <LaptopGlyph /> : <PhoneGlyph size={20} />}</span>
      <span className="devices-item-text">
        <span className="devices-item-label">{label}</span>
        <span className="devices-item-hint">{current === id ? (playing ? "Playing" : "Paused") : hint}</span>
      </span>
      <span className="devices-item-check">{current === id && <CheckGlyph />}</span>
    </button>
  );

  return (
    <div className={`devices-root ${className}`} ref={rootRef}>
      <button
        ref={triggerRef}
        type="button"
        className={`${buttonClass}${open || current === "phone" ? " active" : ""}`}
        aria-label="Connect to a device"
        aria-haspopup="menu"
        aria-expanded={open}
        title="Connect to a device"
        onClick={() => {
          setMessage(null);
          setOpen((o) => !o);
        }}
      >
        <DevicesGlyph />
      </button>
      {open && (
        <div className="devices-popover" role="menu" aria-label="Devices">
          <div className="devices-heading">Connect to a device</div>
          {row("desktop", "This computer", "Play here")}
          {row("phone", phoneName, phoneConnected ? "Connected" : "Not connected")}
          {onStopPhone && (
            <>
              <div className="devices-sep" role="separator" />
              <button
                type="button"
                role="menuitem"
                className="devices-item devices-stop"
                title={`Stop playback on ${phoneName}`}
                aria-label={`Stop on ${phoneName}`}
                onClick={() => {
                  setOpen(false);
                  triggerRef.current?.focus();
                  void onStopPhone();
                }}
              >
                <span className="devices-item-text">Stop on {phoneName}</span>
              </button>
            </>
          )}
          {message && (
            <div className="devices-message" role="status">
              {message}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
