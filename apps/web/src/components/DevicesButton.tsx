import { useState } from "react";
import type { TransferResult } from "../connect/transfer";
import { DevicesGlyph, Stroke } from "../ui/icons";
import { ErrorText, IconButton, Menu, MenuItem, MenuLabel, MenuSeparator, useDropdown } from "../ui";
import "./nowPlaying.css";

export type DeviceId = "desktop" | "phone";

/** A phone, in the player bar's 1.6px stroke style. */
export const PhoneGlyph = ({ size = 16, className }: { size?: number; className?: string }) => (
  <Stroke size={size} className={className}>
    <rect x="6.5" y="2.5" width="11" height="19" rx="2.4" />
    <path d="M10.5 18.5h3" />
  </Stroke>
);

const LaptopGlyph = ({ size = 20 }: { size?: number }) => (
  <Stroke size={size}>
    <rect x="4.5" y="5" width="15" height="10.5" rx="1.6" />
    <path d="M2.5 19h19" />
  </Stroke>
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
  const menu = useDropdown<HTMLDivElement>();
  const { open, setOpen } = menu;
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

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
    <MenuItem
      checked={current === id}
      current={current === id}
      icon={id === "desktop" ? <LaptopGlyph /> : <PhoneGlyph size={20} />}
      description={current === id ? (playing ? "Playing" : "Paused") : hint}
      onSelect={() => void pick(id)}
    >
      {label}
    </MenuItem>
  );

  return (
    <div className={`devices-root ${className}`} ref={menu.wrapRef}>
      <IconButton variant="quiet" active={open || current === "phone"}
        ref={menu.triggerRef}
        className={`${buttonClass}${open || current === "phone" ? " active" : ""}`}
        label="Connect to a device"
        aria-haspopup="menu"
        aria-expanded={open}
        title="Connect to a device"
        onClick={() => {
          setMessage(null);
          setOpen(!open);
        }}
      >
        <DevicesGlyph />
      </IconButton>
      {open && (
        <Menu className="devices-popover" label="Devices" onClose={menu.close}>
          <MenuLabel>Connect to a device</MenuLabel>
          {row("desktop", "This computer", "Play here")}
          {row("phone", phoneName, phoneConnected ? "Connected" : "Not connected")}
          {onStopPhone && (
            <>
              <MenuSeparator />
              <MenuItem
                className="devices-stop"
                title={`Stop playback on ${phoneName}`}
                aria-label={`Stop on ${phoneName}`}
                onSelect={() => {
                  menu.close(true);
                  void onStopPhone();
                }}
              >
                Stop on {phoneName}
              </MenuItem>
            </>
          )}
          {message && (
            <ErrorText as="div" className="devices-message" role="status">
              {message}
            </ErrorText>
          )}
        </Menu>
      )}
    </div>
  );
}
