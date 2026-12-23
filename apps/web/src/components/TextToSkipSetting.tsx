import type { SettingsSaver } from "../lib/useSettingsSaver";
import { SettingItem, SettingsGroup } from "./settingsUi";
import { Switch } from "../ui";

const NEW_BOOKS = [
  {
    field: "default_skip_front_matter",
    id: "settings-skip-front-matter",
    label: "Front matter",
    description: "Copyright page, bylines, dedication.",
  },
  {
    field: "default_skip_captions",
    id: "settings-skip-captions",
    label: "Captions",
    description: "The text under figures and images.",
  },
  {
    field: "default_skip_footnotes",
    id: "settings-skip-footnotes",
    label: "Footnotes",
    description: "Notes at the bottom of the page.",
  },
  {
    field: "default_skip_tables",
    id: "settings-skip-tables",
    label: "Tables",
    description: "Rows and columns, which read poorly aloud.",
  },
  {
    field: "default_skip_references",
    id: "settings-skip-references",
    label: "References",
    description: "The list of sources at the end of a paper or book.",
  },
] as const;

/** Settings > Text to skip: everything that can be left out when a book is
 * read aloud, split by which books a change reaches. */
export function TextToSkipSetting({ saver: { settings, save, errorFor } }: { saver: SettingsSaver }) {
  return (
    <>
      <SettingsGroup
        title="In new books"
        note="For books you add from now on. Change a book you already have from the player bar."
      >
        {NEW_BOOKS.map(({ field, id, label, description }) => (
          <SettingItem key={field} label={label} description={description} htmlFor={id} error={errorFor(field)}>
            <Switch id={id} checked={settings[field]} onChange={(v) => save({ [field]: v })} />
          </SettingItem>
        ))}
      </SettingsGroup>

      <SettingsGroup title="In every book">
        <SettingItem
          label="Start books at the first chapter"
          description="Goes past the cover, copyright, contents and similar pages. They stay in the chapter list."
          htmlFor="settings-start-at-body"
          error={errorFor("start_at_body")}
        >
          <Switch
            id="settings-start-at-body"
            checked={settings.start_at_body ?? true}
            onChange={(v) => save({ start_at_body: v })}
          />
        </SettingItem>
        <SettingItem
          label="Skip photo credits"
          description="Lines like “Getty Images” or “Library of Congress”. A book added before Kotoba did this needs Re-extract text first."
          htmlFor="settings-skip-credits"
          error={errorFor("skip_credits")}
        >
          <Switch
            id="settings-skip-credits"
            checked={settings.skip_credits ?? true}
            onChange={(v) => save({ skip_credits: v })}
          />
        </SettingItem>
      </SettingsGroup>
    </>
  );
}
