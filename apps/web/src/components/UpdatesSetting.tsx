import { useEffect, useState } from "react";
import type { AvailableUpdate, InstallState, UpdatesBridge, UpdatesState } from "../lib/desktop";
import { serverState } from "../lib/server";
import { UPDATE_MARK_EVENT } from "./useAvailableUpdate";
import { SettingItem, SettingsGroup } from "./settingsUi";
import { VersionList } from "./VersionList";
import { Button, ErrorText, Hint, ProgressBar, Switch } from "../ui";

function statusText(state: UpdatesState): string {
  const yours = state.isTestBuild ? `${state.currentVersion}, a test build` : state.currentVersion;
  if (state.available)
    return `${state.available.testBuild ? "Test build" : "Kotoba"} ${state.available.version} is available. You have ${yours}.`;
  const have = `You have Kotoba ${yours}.`;
  if (state.checkedAt == null) return have;
  return `${have} No newer version on ${new Date(state.checkedAt).toLocaleDateString()}.`;
}

const pct = (s: InstallState) => (s.total > 0 ? Math.min(100, Math.round((s.received / s.total) * 100)) : 0);

/** Install, its progress, then "Restart to update" / "Later" (ADR 0047): an
 * AppImage or Windows install updating itself from GitHub, on a click only. */
export function InstallUpdate({
  bridge,
  available,
  install,
  compact = false,
}: {
  bridge: UpdatesBridge;
  available: Pick<AvailableUpdate, "version">;
  install: InstallState;
  /** In the version list: no explanation, a short button. */
  compact?: boolean;
}) {
  const [later, setLater] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const forThis = install.version === available.version;
  const phase = forThis ? install.phase : "idle";

  async function start() {
    setError(null);
    try {
      const r = await bridge.install!(available.version);
      if ("error" in r) setError(r.error);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  if (phase === "backup")
    return (
      <div className="settings-update-install">
        <Hint className="settings-desc" role="status">
          Backing up your library before installing Kotoba {available.version}…
        </Hint>
      </div>
    );

  if (phase === "downloading")
    return (
      <div className="settings-update-install">
        <ProgressBar className="voice-model-progress" size="sm" value={pct(install)} label={`Downloading Kotoba ${available.version}`} />
        <Hint className="settings-desc">Downloading Kotoba {available.version}… {pct(install)}%</Hint>
        <Button className="settings-voice-button" onClick={() => void bridge.cancelInstall?.()}>
          Cancel
        </Button>
      </div>
    );

  if (phase === "ready") {
    const whenLater =
      install.kind === "nsis"
        ? "It installs when you quit Kotoba."
        : "The new version starts the next time you open Kotoba.";
    return (
      <div className="settings-update-install">
        <Hint className="settings-desc" role="status">
          Kotoba {available.version} is downloaded and checked. {later ? whenLater : "Restart Kotoba to start using it."}
          {!later && install.kind === "nsis" && " Its window stays away for up to a minute, then it opens by itself."}
        </Hint>
        {!later && (
          <div className="settings-update-actions">
            <Button className="settings-voice-button" onClick={() => void bridge.restart?.()}>
              Restart to update
            </Button>
            <Button className="settings-voice-button" onClick={() => setLater(true)}>
              Later
            </Button>
          </div>
        )}
      </div>
    );
  }

  const failed = forThis && phase === "error" ? install.error : error;
  return (
    <div className="settings-update-install">
      {!compact && (
        <Hint className="settings-desc">
          Kotoba backs up your library, downloads the new version from GitHub, checks it against the release&apos;s list
          of files, and installs it over this one. Your library and settings stay as they are.
          {install.kind === "nsis" &&
            " Windows may warn that the installer is from an unknown publisher: Kotoba's installer isn't signed yet."}
        </Hint>
      )}
      {failed && (
        <ErrorText as="div" className="settings-error">
          {failed}
        </ErrorText>
      )}
      <Button className="settings-voice-button" onClick={() => void start()}>
        {failed ? "Try again" : compact ? "Install" : `Install Kotoba ${available.version}`}
      </Button>
    </div>
  );
}

/** What a notice about a new version scrolls Settings to. */
export const UPDATES_GROUP_ID = "settings-updates";

/** Desktop only: the Updates group in Settings > General (ADR 0039). Nothing here uses the network
 * except the buttons and, once turned on, the weekly check. */
export function UpdatesSetting({ bridge }: { bridge: UpdatesBridge }) {
  const [state, setState] = useState<UpdatesState | null>(null);
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirmTest, setConfirmTest] = useState(false);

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
    const offInstall = bridge.onInstall?.((install) => !cancelled && setState((s) => (s ? { ...s, install } : s)));
    return () => {
      cancelled = true;
      off();
      offInstall?.();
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

  async function setTestBuilds(on: boolean) {
    setError(null);
    setConfirmTest(false);
    try {
      setState(await bridge.setTestBuilds!(on));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      return;
    }
    // The confirmation says so: show the newest one right away.
    if (on) await check();
  }

  async function skip(version: string | null) {
    setError(null);
    try {
      setState(await bridge.skip!(version));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  // The mark on Settings (useAvailableUpdate) follows what is shown here.
  const marked = state?.available && !state.available.skipped ? state.available.version : null;
  useEffect(() => {
    if (state) window.dispatchEvent(new CustomEvent(UPDATE_MARK_EVENT, { detail: marked }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [!state, marked]);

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
      <SettingsGroup title="Updates" id={UPDATES_GROUP_ID}>
        {error ? <ErrorText as="div" className="settings-error">{error}</ErrorText> : <p className="settings-loading">Loading…</p>}
      </SettingsGroup>
    );
  const { available, packageManager, install } = state;
  // A folder Kotoba can't write to (AppImage) means the link after all.
  const unwritable = !!install && install.code === "unwritable" && install.version === available?.version;
  const selfInstall = !!install?.self && !!bridge.install && !unwritable;
  return (
    <>
      <SettingsGroup title="Updates" id={UPDATES_GROUP_ID}>
        <SettingItem
          label="Check for updates"
          description="Asks GitHub, where Kotoba is published, for the latest version. Nothing about you, your computer or your books is sent; like any website, GitHub sees your IP address."
          status={{ id: "settings-updates-status", text: statusText(state) }}
        >
          <Button className="settings-voice-button" disabled={checking} onClick={() => void check()}>
            {checking ? "Checking…" : "Check now"}
          </Button>
        </SettingItem>
        {error && (
          <ErrorText as="div" className="settings-error">
            {error}
          </ErrorText>
        )}
        <SettingItem
          label={state.testBuilds ? "Check once a day" : "Check once a week"}
          description="Kotoba checks by itself while it's open, and tells you when there's a new version. Off: it only checks when you press the button."
          htmlFor="settings-updates-weekly"
        >
          <Switch id="settings-updates-weekly" checked={state.weekly} onChange={(on) => void setWeekly(on)} />
        </SettingItem>
        {bridge.setTestBuilds && (
          <details className="settings-advanced">
            <summary>Advanced</summary>
            <SettingItem
              label="Show test builds"
              description="Also offers the newest test build: what's coming next, before it is released. A new one comes out every night something changed."
              htmlFor="settings-updates-test-builds"
            >
              <Switch
                id="settings-updates-test-builds"
                checked={!!state.testBuilds || confirmTest}
                onChange={(on) => (on ? setConfirmTest(true) : void setTestBuilds(false))}
              />
            </SettingItem>
            {confirmTest && (
              <div className="settings-confirm" role="alertdialog" aria-label="Show test builds?">
                <Hint className="settings-desc">
                  Test builds are less tested than releases, and can change your library&apos;s format before a release
                  does. Going back to a release may then need a forced downgrade or restoring a backup. Kotoba asks GitHub
                  for the newest one right away.
                </Hint>
                <div className="settings-update-actions">
                  <Button className="settings-voice-button" onClick={() => void setTestBuilds(true)}>
                    Show test builds
                  </Button>
                  <Button className="settings-voice-button" onClick={() => setConfirmTest(false)}>
                    Cancel
                  </Button>
                </div>
              </div>
            )}
          </details>
        )}
      </SettingsGroup>
      {available && (
        <SettingsGroup
          title={available.testBuild ? `Test build ${available.version}` : `New in ${available.version}`}
          id="settings-update-available"
        >
          <div className="settings-update">
            {packageManager === "aur" ? (
              <Hint className="settings-desc">
                You installed Kotoba from the AUR, so update it with your package manager or AUR helper (package{" "}
                <code>kotoba-audiobooks-bin</code>). It can take a little while before the new version is there.
              </Hint>
            ) : selfInstall ? (
              <InstallUpdate bridge={bridge} available={available} install={install} />
            ) : (
              <>
                {unwritable && (
                  <ErrorText as="div" className="settings-error">
                    {install?.error}
                  </ErrorText>
                )}
                <Hint className="settings-desc">
                  {serverState()
                    ? "To update, run this in the folder with the server's compose.yml: docker compose pull && docker compose up -d"
                    : install?.kind === "deb" || install?.kind === "pacman"
                    ? "Your package manager owns this copy of Kotoba: download the new package and install it over this one."
                    : "Kotoba doesn't update itself here: download the new version and install it over this one."}
                </Hint>
              </>
            )}
            <a href={available.url} target="_blank" rel="noreferrer">
              {packageManager || selfInstall || serverState() ? "Read more on GitHub" : `Download Kotoba ${available.version} from GitHub`}
            </a>
            {bridge.skip && !(install?.version === available.version && install.phase !== "idle" && install.phase !== "error") && (
              <div className="settings-update-actions">
                {available.skipped && (
                  <Hint className="settings-desc">
                    You skipped this version. Kotoba tells you again when there is a newer one.
                  </Hint>
                )}
                <Button
                  variant="link"
                  className="dl-link"
                  onClick={() => void skip(available.skipped ? null : available.version)}
                >
                  {available.skipped ? "Don't skip it" : "Skip this version"}
                </Button>
              </div>
            )}
            {available.notes && (
              <div className="settings-update-notes" tabIndex={0} role="region" aria-label="Release notes">
                {available.notes}
              </div>
            )}
          </div>
        </SettingsGroup>
      )}
      {install?.self && bridge.versions && <VersionList bridge={bridge} install={install} currentVersion={state.currentVersion} />}
    </>
  );
}
