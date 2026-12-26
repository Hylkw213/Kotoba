import { useState } from "react";
import type { InstallState, UpdatesBridge, VersionEntry, VersionList as Versions } from "../lib/desktop";
import { InstallUpdate } from "./UpdatesSetting";
import { SettingsGroup } from "./settingsUi";
import { Button, ErrorText, Hint, TextInput } from "../ui";

/** Going back past a library format change (#320): only after reading what
 * it may break and typing the version number. */
function ForceInstall({
  bridge,
  entry,
  currentVersion,
  onCancel,
}: {
  bridge: UpdatesBridge;
  entry: VersionEntry;
  currentVersion: string;
  onCancel: () => void;
}) {
  const [typed, setTyped] = useState("");
  const [error, setError] = useState<string | null>(null);
  const id = `settings-force-${entry.version.replace(/\W/g, "-")}`;

  async function force() {
    setError(null);
    try {
      const r = await bridge.install!(entry.version, typed);
      if ("error" in r) setError(r.error);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  return (
    <div className="settings-confirm settings-force" role="alertdialog" aria-labelledby={`${id}-title`}>
      <p className="settings-force-title" id={`${id}-title`}>
        Install Kotoba {entry.version} anyway?
      </p>
      <Hint as="ul" className="settings-desc">
        <li>
          It uses an older library format. Listening progress, bookmarks and other changes made since may be lost.
        </li>
        <li>Expect errors: your library may not open at all.</li>
        <li>
          Your library is backed up first, to <strong>Documents › Kotoba backups</strong>. To go back, install Kotoba{" "}
          {currentVersion} again, then restore that backup in Settings › Backup if anything is missing. If{" "}
          {entry.version} doesn&apos;t start, download {currentVersion} from Kotoba&apos;s releases page on GitHub: your
          library is still there.
        </li>
        <li>
          Versions released before Kotoba checked the library format don&apos;t check it at all: they open your library
          without any warning.
        </li>
      </Hint>
      <Hint as="label" className="settings-desc" htmlFor={id}>
        Type <strong>{entry.version}</strong> to confirm
      </Hint>
      <TextInput size="sm"
        id={id}
        className="settings-force-input"
        autoComplete="off"
        spellCheck={false}
        value={typed}
        onChange={(e) => setTyped(e.target.value)}
      />
      {error && (
        <ErrorText as="div" className="settings-error">
          {error}
        </ErrorText>
      )}
      <div className="settings-update-actions">
        <Button
          variant="danger"
          className="settings-voice-button phone-danger"
          disabled={typed !== entry.version}
          onClick={() => void force()}
        >
          Force install {entry.version}
        </Button>
        <Button className="settings-voice-button" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </div>
  );
}

function VersionRow({
  bridge,
  entry,
  install,
  currentVersion,
}: {
  bridge: UpdatesBridge;
  entry: VersionEntry;
  install: InstallState;
  currentVersion: string;
}) {
  const [forcing, setForcing] = useState(false);
  const busy = install.version === entry.version && install.phase !== "idle";
  return (
    <li className="settings-version">
      <div className="settings-version-head">
        <span className="settings-version-name">
          {entry.testBuild ? "Test build" : "Kotoba"} {entry.version}
        </span>
        {entry.installed && <span className="settings-version-tag">Installed</span>}
        {!entry.installed && entry.needsForce && (
          <span className="settings-version-note">
            {entry.fit === "older" ? "Uses an older library format" : "Its library format isn't known"}
          </span>
        )}
      </div>
      {entry.notes && (
        <details className="settings-version-notes">
          <summary>What&apos;s in it</summary>
          <div className="settings-update-notes" tabIndex={0} role="region" aria-label={`Release notes for ${entry.version}`}>
            {entry.notes}
          </div>
        </details>
      )}
      {entry.installed ? null : busy || !entry.needsForce ? (
        <InstallUpdate bridge={bridge} available={entry} install={install} compact />
      ) : forcing ? (
        <ForceInstall bridge={bridge} entry={entry} currentVersion={currentVersion} onCancel={() => setForcing(false)} />
      ) : (
        <div className="settings-update-actions">
          <Button className="settings-voice-button" disabled>
            Install
          </Button>
          <Button variant="link" className="dl-link" onClick={() => setForcing(true)}>
            Force install…
          </Button>
        </div>
      )}
    </li>
  );
}

/** Settings > Updates > All versions (#320): any release from 1.0 on, newest
 * first, going back included. Asks GitHub only when the button is pressed. */
export function VersionList({ bridge, install, currentVersion }: { bridge: UpdatesBridge; install: InstallState; currentVersion: string }) {
  const [list, setList] = useState<Versions | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function load() {
    setLoading(true);
    setError(null);
    try {
      const r = await bridge.versions!();
      if ("error" in r) setError(r.error);
      else setList(r);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }

  return (
    <SettingsGroup title="All versions" id="settings-all-versions">
      <div className="settings-update">
        <Hint className="settings-desc">
          Install any version from 1.0 on, an older one too. Your library is backed up before each install; Kotoba keeps the
          five newest of those backups, and the last one from before you left a release.
        </Hint>
        <Button className="settings-voice-button" disabled={loading} onClick={() => void load()}>
          {loading ? "Asking GitHub…" : list ? "Refresh the list" : "Show all versions"}
        </Button>
        {error && (
          <ErrorText as="div" className="settings-error">
            {error}
          </ErrorText>
        )}
        {list &&
          (list.versions.length === 0 ? (
            <Hint className="settings-desc">There are no versions to choose from yet.</Hint>
          ) : (
            <ul className="settings-versions" aria-label="Kotoba versions">
              {list.versions.map((v) => (
                <VersionRow key={v.version} bridge={bridge} entry={v} install={install} currentVersion={currentVersion} />
              ))}
            </ul>
          ))}
      </div>
    </SettingsGroup>
  );
}
