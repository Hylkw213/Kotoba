import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";
import type { SettingsSaver } from "../lib/useSettingsSaver";
import { LanguagesSetting } from "./LanguagesSetting";

const api = vi.hoisted(() => ({
  listLearningModels: vi.fn(async () => []),
  listDictionaries: vi.fn(async () => [
    { learning: "fi", reading: "en", name: "Wiktionary", license: "CC", installed: false, size_mb: 274, progress: 12, error: null },
  ]),
  removeDictionary: vi.fn(async () => []),
}));
vi.mock("../api/learning", () => api);
vi.mock("../api/sse", () => ({ globalEventsUrl: () => "/events", subscribeToEvents: () => ({ close() {} }) }));

it("stops the download of a dictionary", async () => {
  const box = document.body.appendChild(document.createElement("div"));
  const root = createRoot(box);
  const saver = { settings: { languages_read: [] }, save: vi.fn(), errorFor: () => null } as unknown as SettingsSaver;
  await act(async () => root.render(<LanguagesSetting saver={saver} />));
  const cancel = [...box.querySelectorAll("button")].find((b) => b.textContent === "Cancel")!;
  await act(async () => cancel.click());
  expect(api.removeDictionary).toHaveBeenCalledWith("fi", "en");
  expect(box.textContent).not.toContain("Finnish");
  act(() => root.unmount());
  box.remove();
});
