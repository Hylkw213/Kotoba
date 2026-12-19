import { useEffect, useState } from "react";
import type { UpdatesBridge, UpdatesState } from "../lib/desktop";
import { SettingItem, SettingsGroup, Switch } from "./settingsUi";

function statusText(state: UpdatesState): string {
  if (state.available) return `Kotoba ${state.available.version} is available. You have ${state.currentVersion}.`;
  const have = `You have Kotoba ${state.currentVersion}.`;
  if (state.checkedAt == null) return have;
  return `${have} No newer version on ${new Date(state.checkedAt).toLocaleDateString()}.`;
}

/** Desktop only: the Updates group in Settings > General (ADR 0039). Nothing here uses the network
 * except the button and, once turned on, the weekly check. */
export function UpdatesSetting({ bridge }: { bridge: UpdatesBridge }) {
  const [state, setState] = useState<UpdatesState | null>(null);
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    const load = () =>
      bridge
        .get()
        .then((s) => !cancelled && setState(s))
        .catch((e: unknown) => !cancelled && setError(e instanceof Error ? e.message : String(e)));
    void load();
    // The weekly check can finish while this is open (right after it's
    // turned on, for one).
    const off = bridge.onFound(() => void load());
    return () => {
      cancelled = true;
      off();
    };
  }, [bridge]);

  async function check() {
    setChecking(true);
    setError(null);
    try {
      const result = await bridge.check();
      if ("error" in result) setError(result.error);
      else setState(result);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setChecking(false);
    }
  }

  async function setWeekly(on: boolean) {
    setError(null);
    try {
      setState(await bridge.setWeekly(on));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  if (!state)
    return (
      <SettingsGroup title="Updates">
        {error ? <div className="settings-error">{error}</div> : <p className="settings-loading">Loading…</p>}
      </SettingsGroup>
    );
  const { available, packageManager } = state;
  return (
    <>
      <SettingsGroup title="Updates">
        <SettingItem
          label="Check for updates"
          description="Asks GitHub, where Kotoba is published, for the latest version. Nothing about you, your computer or your books is sent; like any website, GitHub sees your IP address."
          status={{ id: "settings-updates-status", text: statusText(state) }}
        >
          <button type="button" className="settings-voice-button" disabled={checking} onClick={() => void check()}>
            {checking ? "Checking…" : "Check now"}
          </button>
        </SettingItem>
        {error && (
          <div className="settings-error" role="alert">
            {error}
          </div>
        )}
        <SettingItem
          label="Check once a week"
          description="Kotoba checks by itself while it's open, and tells you when there's a new version. Off: it only checks when you press the button."
          htmlFor="settings-updates-weekly"
        >
          <Switch id="settings-updates-weekly" checked={state.weekly} onChange={(on) => void setWeekly(on)} />
        </SettingItem>
      </SettingsGroup>
      {available && (
        <SettingsGroup title={`New in ${available.version}`} id="settings-update-available">
          <div className="settings-update">
            {packageManager === "aur" ? (
              <p className="settings-desc">
                You installed Kotoba from the AUR, so update it with your package manager or AUR helper (package{" "}
                <code>kotoba-audiobooks-bin</code>). It can take a little while before the new version is there.
              </p>
            ) : (
              <p className="settings-desc">Kotoba doesn't update itself: download the new version and install it over this one.</p>
            )}
            <a href={available.url} target="_blank" rel="noreferrer">
              {packageManager ? "Read more on GitHub" : `Download Kotoba ${available.version} from GitHub`}
            </a>
            {available.notes && (
              <div className="settings-update-notes" tabIndex={0} role="region" aria-label="Release notes">
                {available.notes}
              </div>
            )}
          </div>
        </SettingsGroup>
      )}
    </>
  );
}
