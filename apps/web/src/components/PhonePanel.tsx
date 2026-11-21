import { useCallback, useEffect, useRef, useState } from "react";
import { useEscapeToClose } from "../lib/useEscapeToClose";
import {
  phoneBridge,
  type PhoneBridge,
  type PhoneDeviceStatus,
  type PhonePairing,
} from "../lib/desktop";
import "../settings.css";
import { IconClose } from "./modalIcons";

/** "just now", "5 min ago", ... for a past epoch-ms timestamp. */
export function relativeTime(ts: number | null, now: number): string {
  if (!ts) return "never";
  const s = Math.max(0, Math.round((now - ts) / 1000));
  if (s < 45) return "just now";
  const m = Math.round(s / 60);
  if (m < 60) return `${m} min ago`;
  const h = Math.round(m / 60);
  if (h < 24) return `${h} h ago`;
  return `${Math.round(h / 24)} d ago`;
}

function formatCountdown(ms: number): string {
  const total = Math.max(0, Math.ceil(ms / 1000));
  const m = Math.floor(total / 60);
  const s = total % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}

function errorText(_code: string | undefined, message: string | undefined): string {
  return message ? `Phone connection error: ${message}` : "Phone connection error.";
}

export function PhonePanel({ onClose }: { onClose: () => void }) {
  useEscapeToClose(onClose);
  const bridgeRef = useRef<PhoneBridge | null>(phoneBridge());
  const [devices, setDevices] = useState<PhoneDeviceStatus[]>([]);
  const [searching, setSearching] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [pairing, setPairing] = useState<PhonePairing | null>(null);
  const [pairingBusy, setPairingBusy] = useState(false);
  const [confirmId, setConfirmId] = useState<string | null>(null);
  const [now, setNow] = useState(() => Date.now());
  const pairingRef = useRef<PhonePairing | null>(null);
  pairingRef.current = pairing;

  const refresh = useCallback(() => {
    bridgeRef.current
      ?.status()
      .then((st) => {
        setDevices(st.devices);
        setSearching(st.searching);
      })
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    const bridge = bridgeRef.current;
    if (!bridge) return;
    let alive = true;
    const unsubscribe = bridge.onStatus((ev) => {
      if (!alive) return;
      if (ev.type === "paired") {
        setPairing(null);
        setNotice(ev.device?.name ? `${ev.device.name} is paired.` : "Phone paired.");
        refresh();
      } else if (ev.type === "connected" || ev.type === "disconnected") {
        refresh();
      } else if (ev.type === "searching") {
        setSearching(ev.active);
      } else if (ev.type === "error") {
        setError(errorText(ev.code, ev.message));
      }
    });
    refresh();
    return () => {
      alive = false;
      unsubscribe();
      if (pairingRef.current) void bridge.cancelPairing();
    };
  }, [refresh]);

  // One-second tick drives the countdown and "last seen" labels.
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, []);

  async function startPairing(): Promise<void> {
    const bridge = bridgeRef.current;
    if (!bridge) return;
    setPairingBusy(true);
    setNotice(null);
    try {
      setPairing(await bridge.createPairing());
      setNow(Date.now());
    } catch (e) {
      const err = e as { code?: string; message?: string };
      setError(errorText(err?.code, err?.message));
    } finally {
      setPairingBusy(false);
    }
  }

  function cancelPairing(): void {
    void bridgeRef.current?.cancelPairing();
    setPairing(null);
  }

  async function revoke(id: string): Promise<void> {
    setConfirmId(null);
    try {
      await bridgeRef.current?.revokeDevice(id);
    } catch {
      setError("Could not revoke that phone.");
    }
    refresh();
  }

  const remaining = pairing ? pairing.expiresAt - now : 0;
  const expired = pairing !== null && remaining <= 0;

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div
        className="modal phone-panel"
        role="dialog"
        aria-label="Phone"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="modal-header">
          <h2>Phone</h2>
          <button className="modal-close" aria-label="Close" onClick={onClose}><IconClose /></button>
        </div>
        <div className="phone-body">
          {error && (
            <p className="settings-error" role="alert">
              {error}
            </p>
          )}
          {notice && (
            <p className="phone-notice" role="status">
              {notice}
            </p>
          )}

          {pairing ? (
            <section className="phone-pairing" aria-label="Pair a new phone">
              <img
                className="phone-qr"
                src={pairing.qrDataUrl}
                alt="QR code to scan with the Kotoba phone app"
                width={220}
                height={220}
              />
              {expired ? (
                <>
                  <p className="settings-desc">This code has expired.</p>
                  <button type="button" className="settings-voice-button" onClick={() => void startPairing()}>
                    New code
                  </button>
                </>
              ) : (
                <>
                  <ol className="phone-steps">
                    <li>Open Kotoba on your phone.</li>
                    <li>Make sure your phone and computer are on the same Wi-Fi.</li>
                    <li>Scan this code.</li>
                  </ol>
                  <p className="settings-desc" aria-live="off">
                    Expires in {formatCountdown(remaining)}.
                  </p>
                </>
              )}
              {!expired && searching && (
                <p className="settings-desc phone-searching" role="status">
                  Looking for your phone…
                </p>
              )}
              <button type="button" className="settings-voice-button" onClick={cancelPairing}>
                Cancel
              </button>
            </section>
          ) : (
            <section aria-label="Paired phones">
              <h3 className="phone-heading">Paired phones</h3>
              {devices.length === 0 ? (
                <p className="settings-desc">No phones paired yet.</p>
              ) : (
                <ul className="phone-devices">
                  {devices.map((d) => (
                    <li key={d.id} className="phone-device">
                      <span
                        className={`phone-dot${d.connected ? " connected" : ""}`}
                        role="img"
                        aria-label={d.connected ? "Connected" : "Not connected"}
                      />
                      <span className="phone-device-text">
                        <span className="settings-label">{d.name}</span>
                        <span className="settings-desc">
                          {d.connected
                            ? "Connected"
                            : `Not connected · last seen ${relativeTime(d.lastSeenAt, now)}`}
                        </span>
                        {d.lastIp && <span className="settings-desc phone-ip">{d.lastIp}</span>}
                      </span>
                      {confirmId === d.id ? (
                        <span className="phone-confirm">
                          <span>Revoke {d.name}?</span>
                          <button
                            type="button"
                            className="settings-voice-button phone-danger"
                            onClick={() => void revoke(d.id)}
                          >
                            Confirm revoke
                          </button>
                          <button
                            type="button"
                            className="settings-voice-button"
                            onClick={() => setConfirmId(null)}
                          >
                            Keep
                          </button>
                        </span>
                      ) : (
                        <button
                          type="button"
                          className="settings-voice-button"
                          aria-label={`Revoke ${d.name}`}
                          onClick={() => setConfirmId(d.id)}
                        >
                          Revoke
                        </button>
                      )}
                    </li>
                  ))}
                </ul>
              )}
              <button
                type="button"
                className="settings-voice-button phone-pair-button"
                disabled={pairingBusy}
                onClick={() => void startPairing()}
              >
                Pair a new phone
              </button>
            </section>
          )}

          <details className="phone-help">
            <summary>Not connecting?</summary>
            <ul className="settings-desc">
              <li>Your phone and computer must be on the same Wi-Fi (not a guest network).</li>
              <li>Kotoba must be open on your phone.</li>
              <li>Guest or isolated Wi-Fi networks block device-to-device traffic.</li>
            </ul>
          </details>

          <p className="settings-desc">
            Get the Android app: build it with <code>just mobile-apk</code>
          </p>
        </div>
      </div>
    </div>
  );
}
