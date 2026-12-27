import { useEffect, useState } from "react";
import * as api from "../api/client";
import { useReaderStore } from "../store/reader";
import { getDesktopBridge } from "../lib/desktop";
import { serverState, serverUpdates } from "../lib/server";
import { saveLibraryFolder } from "../lib/libraryFolder";
import { type SettingsSaver, useSettingsSaver } from "../lib/useSettingsSaver";
import { EngineVoicePicker } from "./EngineVoicePicker";
import {
  IconChip,
  IconNavBackup,
  IconNavBooks,
  IconNavDisk,
  IconNavPlayback,
  IconNavServer,
  IconNavSettings,
  IconNavStats,
  IconNavWords,
  IconTextCleanup,
  IconVoices,
} from "../ui/icons";
import { StatsTab } from "./StatsTab";
import { AppearanceSetting } from "./AppearanceSetting";
import { UpdatesSetting } from "./UpdatesSetting";
import { useAvailableUpdate } from "./useAvailableUpdate";
import { BackupSetting } from "./BackupSetting";
import { ServerBackupSetting } from "./ServerBackupSetting";
import { ServerSetting } from "./ServerSetting";
import { PerformanceSetting } from "./PerformanceSetting";
import { PlaybackSetting } from "./PlaybackSetting";
import { StorageSetting } from "./StorageSetting";
import { TextToSkipSetting } from "./TextToSkipSetting";
import { LanguagesSetting } from "./LanguagesSetting";
import { VoicesSetting } from "./VoicesSetting";
import { SettingItem, SettingsGroup } from "./settingsUi";
import "../settings.css";
import { Button, CloseButton, ErrorText, Modal, NavItem, Switch, TextInput } from "../ui";

export type CategoryId =
  | "voices"
  | "playback"
  | "skip"
  | "languages"
  | "library"
  | "storage"
  | "backup"
  | "general"
  | "server"
  | "performance"
  | "stats";

interface Category {
  id: CategoryId;
  label: string;
  Icon: (props: { className?: string }) => React.ReactElement;
}

/** The sidebar: how it sounds, then the books, then the app itself. */
const SECTIONS: { title: string; categories: Category[] }[] = [
  {
    title: "Listening",
    categories: [
      { id: "voices", label: "Voices", Icon: IconVoices },
      { id: "playback", label: "Playback", Icon: IconNavPlayback },
      { id: "skip", label: "Text to skip", Icon: IconTextCleanup },
      { id: "languages", label: "Languages", Icon: IconNavWords },
    ],
  },
  {
    title: "Books",
    categories: [
      { id: "library", label: "Library", Icon: IconNavBooks },
      { id: "storage", label: "Storage", Icon: IconNavDisk },
      { id: "backup", label: "Backup", Icon: IconNavBackup },
    ],
  },
  {
    title: "App",
    categories: [
      { id: "general", label: "General", Icon: IconNavSettings },
      { id: "server", label: "Server", Icon: IconNavServer },
      { id: "performance", label: "Performance", Icon: IconChip },
      { id: "stats", label: "Listening stats", Icon: IconNavStats },
    ],
  },
];

// Remembered for the rest of the session (module state, not persisted).
let lastCategory: CategoryId = "voices";

/** Settings > Library: the folder books come from, and what uploads do. */
function LibrarySetting({ saver }: { saver: SettingsSaver }) {
  const settings = useReaderStore((s) => s.settings);
  const saveSettings = useReaderStore((s) => s.saveSettings);
  const loadLibrary = useReaderStore((s) => s.loadLibrary);
  // `undefined` in a plain browser, which can't reveal absolute paths: there
  // the path is typed instead of picked.
  const desktop = getDesktopBridge();

  // Not one of `saver`'s fields: saving a folder also imports it, and a
  // refused path stays in the field to be corrected.
  const [libraryPathDraft, setLibraryPathDraft] = useState(settings?.library_folder_path ?? "");
  const [librarySaving, setLibrarySaving] = useState(false);
  const [libraryError, setLibraryError] = useState<string | null>(null);
  // "Rescan now": books are imported by themselves at startup and when the
  // folder is saved; this picks up ones added while Kotoba runs.
  const [rescanning, setRescanning] = useState(false);
  const [rescanMessage, setRescanMessage] = useState<string | null>(null);

  async function handleRescan(): Promise<void> {
    if (rescanning) return;
    setRescanning(true);
    setLibraryError(null);
    setRescanMessage(null);
    try {
      const result = await api.syncLibrary();
      await loadLibrary();
      setRescanMessage(
        result.imported > 0
          ? `Imported ${result.imported} new book${result.imported === 1 ? "" : "s"}`
          : "Up to date",
      );
    } catch (err) {
      setLibraryError(err instanceof Error ? err.message : String(err));
    } finally {
      setRescanning(false);
    }
  }

  async function handleLibraryPathCommit(value: string): Promise<void> {
    if (!settings || librarySaving) return;
    const current = settings.library_folder_path ?? "";
    if (value === current) return;
    setLibrarySaving(true);
    setLibraryError(null);
    try {
      await saveLibraryFolder(value, { saveSettings, loadLibrary });
    } catch (err) {
      setLibraryError(String(err));
    } finally {
      setLibrarySaving(false);
    }
  }

  // Desktop-only: native folder dialog in place of typing a path. Commits
  // through the same `handleLibraryPathCommit` the text input uses, so
  // saving/error/auto-sync behavior is identical either way.
  async function handlePickLibraryFolder(): Promise<void> {
    if (!desktop || librarySaving) return;
    const chosen = await desktop.pickFolder(libraryPathDraft || undefined);
    if (chosen === null) return; // cancelled -- leave the current path alone
    setLibraryPathDraft(chosen);
    await handleLibraryPathCommit(chosen);
  }

  async function handleOpenLibraryFolder(): Promise<void> {
    setLibraryError(null);
    const problem = await desktop?.openLibraryFolder?.().catch((e: unknown) => (e instanceof Error ? e.message : String(e)));
    if (problem) setLibraryError(problem);
  }

  function handleClearLibraryFolder(): void {
    if (librarySaving) return;
    setLibraryPathDraft("");
    void handleLibraryPathCommit("");
  }

  // Inside each folder block: a direct child of the group gets a divider.
  const rescanRow = settings?.library_folder_path ? (
    <div className="settings-library-rescan">
      <Button
        className="settings-voice-button settings-library-rescan-button"
        disabled={rescanning || librarySaving}
        onClick={() => void handleRescan()}
      >
        {rescanning ? "Rescanning…" : "Rescan now"}
      </Button>
      <span className="settings-library-caption" role="status">
        {rescanMessage ?? "Looks for books added since Kotoba started."}
      </span>
    </div>
  ) : null;

  const formats = "PDF, EPUB, MOBI, Word, text and Markdown";
  return (
    <>
      <SettingsGroup title="Library folder">
        {desktop ? (
          <div className="settings-library-block">
            <div className="settings-library-path-desktop">
              <span className={`settings-library-path-display${libraryPathDraft ? "" : " is-unset"}`}>
                {libraryPathDraft || "Not set"}
              </span>
              {libraryPathDraft && (
                <Button
                  className="settings-library-clear-button"
                  disabled={librarySaving}
                  onClick={handleClearLibraryFolder}
                >
                  Clear
                </Button>
              )}
              {libraryPathDraft && desktop.openLibraryFolder && (
                <Button
                  className="settings-library-open-button"
                  disabled={librarySaving}
                  onClick={() => void handleOpenLibraryFolder()}
                >
                  Open folder
                </Button>
              )}
              <Button
                className="settings-library-choose-button"
                disabled={librarySaving}
                onClick={() => void handlePickLibraryFolder()}
              >
                Choose folder…
              </Button>
            </div>
            <p className="settings-library-caption">
              Books in this folder ({formats}) are added to your library by themselves. It has to be inside your home
              folder.
            </p>
            {rescanRow}
          </div>
        ) : (
          <div className="settings-library-block">
            <label className="settings-label" htmlFor="settings-library-path">
              Folder path
            </label>
            <TextInput
              id="settings-library-path"
              className="settings-library-path-input"
              placeholder="/home/you/Books"
              value={libraryPathDraft}
              disabled={librarySaving}
              onChange={(e) => setLibraryPathDraft(e.target.value)}
              onBlur={() => void handleLibraryPathCommit(libraryPathDraft)}
              onKeyDown={(e) => {
                if (e.key === "Enter") (e.target as HTMLInputElement).blur();
              }}
            />
            <p className="settings-library-caption">
              {serverState() ? (
                <>
                  Books in this folder ({formats}) are added to your library by themselves, within a few minutes. On the
                  server, <code>/home/kotoba</code> is the folder <code>home</code> in Kotoba&apos;s data folder.
                </>
              ) : (
                <>
                  Books in this folder ({formats}) on the machine running Kotoba are added to your library by
                  themselves. It has to be inside that machine&apos;s home directory (mounted automatically;{" "}
                  <code>~/</code> works), see the README.
                </>
              )}
            </p>
            {rescanRow}
          </div>
        )}
        {libraryError && (
          <ErrorText as="div" className="settings-error">
            {libraryError}
          </ErrorText>
        )}
      </SettingsGroup>

      <SettingsGroup title="Uploads">
        <SettingItem
          label="Listen only"
          description="Deletes an uploaded book for good (not to Trash) once you close it or open another. For books you upload from now on; library books are always kept."
          htmlFor="settings-ephemeral"
          error={saver.errorFor("default_ephemeral")}
        >
          <Switch
            id="settings-ephemeral"
            checked={saver.settings.default_ephemeral ?? false}
            onChange={(v) => saver.save({ default_ephemeral: v })}
          />
        </SettingItem>
      </SettingsGroup>
    </>
  );
}

/** App-level "Settings" dialog (the sidebar's Settings button, `App.tsx`).
 * Every change is saved as it is made (`useSettingsSaver`), so there is no
 * Save button. The defaults for new books (voice, speed, text to skip) never
 * touch books already in the library. */
export function SettingsDialog({
  onClose,
  onOpenBook,
  initialCategory,
  scrollTo,
}: {
  onClose: () => void;
  /** Open on this category instead of the last-used one. */
  initialCategory?: CategoryId;
  /** Element id to scroll into view once the category has rendered. */
  scrollTo?: string;
  /** A book title clicked in the stats pane: close Settings and open it. */
  onOpenBook?: (docId: string) => void;
}) {
  const settings = useReaderStore((s) => s.settings);
  const loadSettings = useReaderStore((s) => s.loadSettings);
  const saver = useSettingsSaver();
  const desktop = getDesktopBridge();

  const availableUpdate = useAvailableUpdate();
  const [pickerOpen, setPickerOpen] = useState(false);
  const [category, setCategoryState] = useState<CategoryId>(initialCategory ?? lastCategory);
  function setCategory(id: CategoryId): void {
    lastCategory = id;
    setCategoryState(id);
  }


  // Fetch once on open if the store hasn't loaded settings yet.
  useEffect(() => {
    if (!settings) void loadSettings();
  }, [settings, loadSettings]);

  useEffect(() => {
    if (initialCategory && scrollTo && settings) {
      document.getElementById(scrollTo)?.scrollIntoView?.({ block: "start" });
    }
    // Once, when the settings first load (the group isn't rendered before).
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [!!settings]);

  // What only the desktop app can do has no category in a browser.
  const hidden = new Set<CategoryId>();
  const onServer = serverState() !== null;
  if (!desktop?.theme && !desktop?.updates) hidden.add("general");
  if (!desktop?.backup && !onServer) hidden.add("backup");
  if (!onServer) hidden.add("server");
  const sections = SECTIONS.map((s) => ({ ...s, categories: s.categories.filter((c) => !hidden.has(c.id)) }));
  const visible = sections.flatMap((s) => s.categories);
  const active = visible.find((c) => c.id === category) ?? visible[0];

  // As tabs work everywhere: one Tab stop, arrow keys between them.
  function onNavKeyDown(e: React.KeyboardEvent): void {
    const at = visible.indexOf(active);
    const to = {
      ArrowDown: at + 1,
      ArrowRight: at + 1,
      ArrowUp: at - 1,
      ArrowLeft: at - 1,
      Home: 0,
      End: visible.length - 1,
    }[e.key];
    if (to === undefined) return;
    e.preventDefault();
    const next = visible[(to + visible.length) % visible.length];
    setCategory(next.id);
    document.getElementById(`settings-tab-${next.id}`)?.focus();
  }

  function pane(): React.ReactNode {
    switch (active.id) {
      case "stats":
        return <StatsTab onSelect={(docId) => onOpenBook?.(docId)} />;
      case "backup":
        if (onServer) return <ServerBackupSetting />;
        return desktop?.backup && <BackupSetting desktop={desktop} bridge={desktop.backup} />;
      case "server":
        return (
          <>
            <ServerSetting />
            <UpdatesSetting bridge={serverUpdates} />
          </>
        );
      case "general":
        return (
          <>
            {desktop?.theme && <AppearanceSetting bridge={desktop.theme} />}
            {desktop?.updates && <UpdatesSetting bridge={desktop.updates} />}
          </>
        );
    }
    if (!saver) return <p className="settings-loading">Loading…</p>;
    switch (active.id) {
      case "voices":
        return (
          <VoicesSetting
            saver={saver}
            onChooseVoice={() => setPickerOpen(true)}
          />
        );
      case "playback":
        return <PlaybackSetting saver={saver} />;
      case "skip":
        return <TextToSkipSetting saver={saver} />;
      case "languages":
        return <LanguagesSetting saver={saver} />;
      case "library":
        return <LibrarySetting saver={saver} />;
      case "storage":
        return <StorageSetting saver={saver} />;
      case "performance":
        return <PerformanceSetting saver={saver} />;
    }
  }

  return (
    <>
      <Modal
        label="Settings"
        className="settings-dialog"
        onClose={onClose}
        initialFocus='[role="tab"][aria-selected="true"]'
      >
        <div className="settings-sidebar">
          <h2 className="settings-title">Settings</h2>
          <div
            className="settings-nav"
            role="tablist"
            aria-orientation="vertical"
            aria-label="Settings categories"
            onKeyDown={onNavKeyDown}
          >
            {sections.map((section) => (
              <div key={section.title} className="settings-nav-section" role="presentation">
                <span className="settings-nav-heading" aria-hidden="true">
                  {section.title}
                </span>
                {section.categories.map(({ id, label, Icon }) => (
                  <NavItem
                    key={id}
                    role="tab"
                    id={`settings-tab-${id}`}
                    selected={active.id === id}
                    tabIndex={active.id === id ? 0 : -1}
                    aria-controls="settings-panel"
                    className="settings-nav-item"
                    icon={<Icon />}
                    badge={id === (onServer ? "server" : "general") && availableUpdate ? 1 : 0}
                    aria-label={id === (onServer ? "server" : "general") && availableUpdate ? `${label}, Kotoba ${availableUpdate} is available` : undefined}
                    onClick={() => setCategory(id)}
                  >
                    <span>{label}</span>
                  </NavItem>
                ))}
              </div>
            ))}
          </div>
        </div>

        <div className="settings-main">
          <div className="settings-main-header">
            <h3 className="settings-pane-title">{active.label}</h3>
            <CloseButton onClick={onClose} />
          </div>
          {/* Keyed, so every category opens scrolled to the top. */}
          <div
            key={active.id}
            className="settings-pane"
            role="tabpanel"
            id="settings-panel"
            aria-labelledby={`settings-tab-${active.id}`}
          >
            {pane()}
          </div>
        </div>
      </Modal>

      {pickerOpen && saver && (
        <EngineVoicePicker
          selected={{ engineId: saver.settings.default_engine_id, voiceId: saver.settings.default_voice_id }}
          onSelect={(engineId, voiceId) => {
            saver.save({ default_engine_id: engineId, default_voice_id: voiceId });
            setPickerOpen(false);
          }}
          onClose={() => setPickerOpen(false)}
        />
      )}
    </>
  );
}
