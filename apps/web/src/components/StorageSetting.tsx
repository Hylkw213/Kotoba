import type { SettingsSaver } from "../lib/useSettingsSaver";
import { LibraryFilesSetting } from "./LibraryFilesSetting";
import { SettingItem, SettingsGroup } from "./settingsUi";
import { StorageAudioList } from "./StorageAudioList";
import { CollectionFoldersSetting, TidySetting } from "./TidyLibrary";
import { Select } from "../ui";

// `settings.opus_bitrate_kbps` choices (api: models.OpusBitrate).
const AUDIO_QUALITY_OPTIONS = [
  { kbps: 16, label: "Smallest files (16 kbps)" },
  { kbps: 24, label: "Small files (24 kbps, default)" },
  { kbps: 32, label: "Balanced (32 kbps)" },
  { kbps: 48, label: "Best (48 kbps)" },
] as const;

/** Settings > Storage: how audio is stored and what's there, and how the
 * library folder is laid out. */
export function StorageSetting({ saver: { settings, save, errorFor } }: { saver: SettingsSaver }) {
  return (
    <>
      <SettingsGroup>
        <SettingItem
          label="Audio quality"
          description="Lower quality takes less space here and on the phone. Audio already made keeps its quality."
          htmlFor="settings-audio-quality"
          error={errorFor("opus_bitrate_kbps")}
        >
          <Select size="sm"
            id="settings-audio-quality"
            value={settings.opus_bitrate_kbps ?? 24}
            // Only the values above are offered, which is the api's Literal.
            onChange={(e) => save({ opus_bitrate_kbps: Number(e.target.value) as 16 | 24 | 32 | 48 })}
          >
            {AUDIO_QUALITY_OPTIONS.map((o) => (
              <option key={o.kbps} value={o.kbps}>
                {o.label}
              </option>
            ))}
          </Select>
        </SettingItem>
      </SettingsGroup>

      <SettingsGroup title="Library folder">
        <TidySetting />
        <CollectionFoldersSetting />
        <LibraryFilesSetting />
      </SettingsGroup>

      <SettingsGroup title="Audio on this computer" note="To keep audio on another drive, open Storage in the sidebar.">
        <StorageAudioList />
      </SettingsGroup>
    </>
  );
}
