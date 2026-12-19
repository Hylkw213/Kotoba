import type { SettingsSaver } from "../lib/useSettingsSaver";
import { NumberField, SettingItem, SettingsGroup, Switch } from "./settingsUi";
import { StorageAudioList } from "./StorageAudioList";

// `settings.opus_bitrate_kbps` choices (api: models.OpusBitrate).
const AUDIO_QUALITY_OPTIONS = [
  { kbps: 16, label: "Smallest files (16 kbps)" },
  { kbps: 24, label: "Small files (24 kbps, default)" },
  { kbps: 32, label: "Balanced (32 kbps)" },
  { kbps: 48, label: "Best (48 kbps)" },
] as const;

/** Settings > Storage: how audio is stored, how long, and what's there. */
export function StorageSetting({ saver: { settings, save, errorFor } }: { saver: SettingsSaver }) {
  const keep = settings.keep_synthesized_audio ?? false;
  return (
    <>
      <SettingsGroup>
        <SettingItem
          label="Audio quality"
          description="Lower quality takes less space here and on the phone. Audio already made keeps its quality."
          htmlFor="settings-audio-quality"
          error={errorFor("opus_bitrate_kbps")}
        >
          <select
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
          </select>
        </SettingItem>
      </SettingsGroup>

      <SettingsGroup
        title="Audio made while listening"
        note="Made again if you play it after it's removed. Prepared books are always kept."
      >
        <SettingItem
          label="Keep audio made while listening"
          htmlFor="settings-keep-audio"
          error={errorFor("keep_synthesized_audio")}
        >
          <Switch
            id="settings-keep-audio"
            checked={keep}
            onChange={(v) => save({ keep_synthesized_audio: v })}
          />
        </SettingItem>
        <SettingItem
          label="Remove unused audio after"
          description="Days since you last listened to the book."
          htmlFor="settings-retention-days"
          error={errorFor("audio_retention_days")}
        >
          <NumberField
            id="settings-retention-days"
            value={settings.audio_retention_days ?? 7}
            unit="days"
            min={1}
            max={365}
            disabled={keep}
            onCommit={(n) => save({ audio_retention_days: n })}
          />
        </SettingItem>
      </SettingsGroup>

      <SettingsGroup title="Audio on this computer">
        <StorageAudioList />
      </SettingsGroup>
    </>
  );
}
