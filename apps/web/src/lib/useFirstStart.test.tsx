import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { Settings } from "../api/types";
import { useReaderStore } from "../store/reader";
import { pickFolder, useSetupStore } from "../store/setup";
import { useFirstStart } from "./useFirstStart";

const api = vi.hoisted(() => ({
  getSettings: vi.fn(),
  listDocuments: vi.fn(),
  updateSettings: vi.fn(),
  syncLibrary: vi.fn(),
  preloadEngine: vi.fn(),
}));
vi.mock("../api/client", async (orig) => ({ ...(await orig<typeof import("../api/client")>()), ...api }));

const settings = (folder: string | null) => ({ library_folder_path: folder }) as Settings;
let root: Root;

function Page() {
  useFirstStart();
  return null;
}
async function load() {
  act(() => root?.unmount());
  root = createRoot(document.createElement("div"));
  await act(async () => root.render(<Page />));
}

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  for (const f of Object.values(api)) f.mockReset();
  api.getSettings.mockResolvedValue(settings(null));
  api.listDocuments.mockResolvedValue([]);
  api.preloadEngine.mockResolvedValue(undefined);
  api.updateSettings.mockResolvedValue(settings("/home/me/Books"));
  localStorage.clear();
  useSetupStore.setState(useSetupStore.getInitialState());
  useReaderStore.setState({ settings: settings(null), documents: [] });
  window.kotobaDesktop = { pickFolder: async () => null };
});
afterEach(() => {
  act(() => root.unmount());
  delete window.kotobaDesktop;
});

it("saves the folder picked before the api was there, once", async () => {
  let answer = (_: Settings) => {};
  api.getSettings.mockReturnValue(new Promise((r) => (answer = r)));
  await load();
  await act(async () => useSetupStore.setState({ status: { phase: "progress", stage: "opening" } }));
  act(() => pickFolder("/home/me/Books"));
  await act(async () => useSetupStore.setState({ status: { phase: "progress", stage: "voice" } }));
  expect(api.updateSettings).not.toHaveBeenCalled();
  await act(async () => answer(settings(null)));
  expect(api.updateSettings).toHaveBeenCalledExactlyOnceWith({ library_folder_path: "/home/me/Books" });
  expect(api.syncLibrary).toHaveBeenCalled();
  expect(localStorage.getItem("kotoba.firstFolder")).toBeNull();
});

it("saves a folder picked in a dialog that was still open when the api came", async () => {
  await load();
  expect(api.updateSettings).not.toHaveBeenCalled();
  await act(async () => pickFolder("/home/me/Books"));
  expect(api.updateSettings).toHaveBeenCalledExactlyOnceWith({ library_folder_path: "/home/me/Books" });
  expect(useSetupStore.getState().folder).toBeNull();
});

it("waits for the page that the desktop loads after the popup", async () => {
  pickFolder("/home/me/Books");
  useSetupStore.setState({ status: { phase: "ready", text: "Kotoba is ready", fraction: 1, blocking: true } });
  await load();
  expect(api.updateSettings).not.toHaveBeenCalled();
  expect(api.preloadEngine).not.toHaveBeenCalled();
  useSetupStore.setState({ status: { phase: "ready" } });
  await load();
  expect(api.updateSettings).toHaveBeenCalledOnce();
});

it("says why the folder was refused", async () => {
  pickFolder("/mnt/gone");
  api.updateSettings.mockRejectedValue(new Error("/mnt/gone is not a folder"));
  await load();
  expect(useSetupStore.getState()).toMatchObject({ folder: null, folderRefused: "/mnt/gone is not a folder" });
});

it("fetches the voice model as soon as the voice is there, also after a restart", async () => {
  useSetupStore.setState({ status: { phase: "progress", stage: "voice" } });
  await load();
  expect(api.preloadEngine).not.toHaveBeenCalled();
  api.listDocuments.mockResolvedValue([{ id: "a" }]); // by now
  await load();
  await act(async () => useSetupStore.setState({ status: { phase: "ready" } }));
  expect(api.preloadEngine).toHaveBeenCalledExactlyOnceWith("kokoro");
  await load();
  expect(api.preloadEngine).toHaveBeenCalledTimes(1);
});

it("leaves alone a library that has books or a folder, one without an api, and a browser", async () => {
  pickFolder("/home/me/Other");
  api.getSettings.mockRejectedValueOnce(new Error("503"));
  await load();
  expect(useSetupStore.getState().folder).toBe("/home/me/Other");
  api.getSettings.mockResolvedValueOnce(settings("/home/me/Books"));
  await load();
  expect(useSetupStore.getState().folder).toBeNull();
  delete window.kotobaDesktop;
  await load();
  expect(api.updateSettings).not.toHaveBeenCalled();
  expect(api.preloadEngine).not.toHaveBeenCalled();
});
