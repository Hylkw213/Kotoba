// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../api/client";
import type { BackupStatus } from "../api/types";
import type { BackupBridge, ChosenBackup, KotobaDesktopBridge } from "../lib/desktop";
import { BackupSetting } from "./BackupSetting";

vi.mock("../api/client");

const IDLE: BackupStatus = {
  kind: null, state: "idle", done_bytes: 0, total_bytes: 0, error: null, window_settings: null, last_restore: null,
  library_unreadable: [],
};
const FOUND: ChosenBackup = {
  name: "kotoba-backup-2026-12-19.zip", created_at: "2026-12-19T12:00:00Z", app_version: "0.3.0", books: 7, voices: 0, audio: false,
  with_text: true, library_files: 0, had_library_folder: true, library_folder: "/home/bob/Books", library_folder_exists: true,
};

let container: HTMLDivElement;
let root: Root;
let bridge: { [K in keyof BackupBridge]: ReturnType<typeof vi.fn> };

const status = (s: Partial<BackupStatus>) => vi.mocked(api.getBackupStatus).mockResolvedValue({ ...IDLE, ...s });
const button = (text: string) => [...container.querySelectorAll("button")].find((b) => b.textContent === text)!;
const click = (text: string) => act(async () => button(text).click());

async function show() {
  const desktop = { pickFolder: vi.fn(async () => "/home/bob/Other") } as unknown as KotobaDesktopBridge;
  await act(async () => root.render(<BackupSetting desktop={desktop} bridge={bridge as unknown as BackupBridge} />));
}

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.useFakeTimers();
  window.localStorage.clear();
  vi.mocked(api.getBackupEstimate).mockResolvedValue({
    books: 3, voices: 2, base_bytes: 20e6, audio_bytes: 2e9, library_bytes: 5e6, library_files: 3,
  });
  status({});
  bridge = {
    create: vi.fn(async () => ({ value: true })),
    choose: vi.fn(async () => ({ value: FOUND })),
    restore: vi.fn(async () => ({ value: true })),
    restart: vi.fn(async () => ({ value: true })),
  };
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});
afterEach(() => {
  act(() => root.unmount());
  container.remove();
  vi.useRealTimers();
  vi.resetAllMocks();
});

describe("BackupSetting", () => {
  it("shows the size for what is included, backs up and follows the progress", async () => {
    window.localStorage.setItem("player.volume", "0.4");
    window.localStorage.setItem("panels.sidebarWidth", "300");
    await show();
    expect(container.textContent).toContain("3 books and 2 voices you made, about 20 MB");
    await act(async () => container.querySelector<HTMLInputElement>("#settings-backup-audio")!.click());
    expect(container.textContent).toContain("3 books and 2 voices you made, about 2.0 GB");

    status({ kind: "backup", state: "running", done_bytes: 5e8, total_bytes: 2e9 });
    await click("Back up…");
    expect(bridge.create).toHaveBeenCalledWith({ audio: true, library: false, windowSettings: { "player.volume": "0.4" } });
    expect(container.textContent).toContain("500 MB of 2.0 GB");
    status({ kind: "backup", state: "done" });
    await act(async () => vi.advanceTimersByTimeAsync(600));
    expect(container.textContent).toContain("The backup is done.");
  });

  it("says only of an older backup that its books are read again (#207)", async () => {
    bridge.choose.mockResolvedValue({ value: { ...FOUND, with_text: false } });
    await show();
    await click("Restore…");
    expect(container.textContent).toContain("reads every book again");
  });

  it("shows what is in a backup and asks before replacing anything", async () => {
    await show();
    await click("Restore…");
    expect(container.textContent).toContain("7 books");
    expect(container.textContent).toContain("This replaces the 3 books");
    expect(container.textContent).not.toContain("reads every book again"); // #207: it brings the text
    expect(bridge.restore).not.toHaveBeenCalled();
    await click("Cancel");
    expect(bridge.restore).not.toHaveBeenCalled();

    await click("Restore…");
    await click("Choose…");
    status({
      kind: "restore", state: "ready",
      window_settings: { "player.volume": "0.2", "somebody.else": "x" },
    });
    await click("Replace my library");
    expect(bridge.restore).toHaveBeenCalledWith("/home/bob/Other");
    expect(window.localStorage.getItem("player.volume")).toBeNull();
    await click("Restart now");
    expect(bridge.restart).toHaveBeenCalledOnce();
    expect(window.localStorage.getItem("player.volume")).toBe("0.2");
    expect(window.localStorage.getItem("somebody.else")).toBeNull();
  });

  it("counts the voices in a backup that has any", async () => {
    bridge.choose.mockResolvedValue({ value: { ...FOUND, voices: 1 } });
    await show();
    await click("Restore…");
    expect(container.textContent).toContain("7 books and 1 voice you made, made on");
  });

  it("drops a library folder that neither exists nor comes along", async () => {
    bridge.choose.mockResolvedValue({ value: { ...FOUND, library_folder_exists: false } });
    await show();
    await click("Restore…");
    await click("Replace my library");
    expect(bridge.restore).toHaveBeenCalledWith(null);
  });

  it("drops the last job's error once another backup is chosen", async () => {
    status({ kind: "restore", state: "failed", error: "This file is damaged, or it isn't a Kotoba backup." });
    await show();
    expect(container.textContent).toContain("This file is damaged");
    await click("Restore…");
    expect(container.textContent).toContain(FOUND.name);
    expect(container.querySelector('[role="alert"]')).toBeNull();
  });

  it("names the library books a backup left out", async () => {
    status({ kind: "backup", state: "done", library_unreadable: ["Asimov/Foundation.epub"] });
    await show();
    expect(container.textContent).toContain("The backup is done.");
    expect(container.textContent).toContain("One book in your library folder couldn't be read");
    expect(container.textContent).toContain("Asimov/Foundation.epub");
  });

  it("shows errors from the file, the job and the last start", async () => {
    bridge.choose.mockResolvedValue({ error: "This file is damaged." });
    status({ kind: "backup", state: "failed", error: "Not enough disk space to write the backup.", last_restore: "failed" });
    await show();
    expect(container.textContent).toContain("Not enough disk space");
    expect(container.textContent).toContain("your library is as it was before");
    await click("Restore…");
    expect(container.textContent).toContain("This file is damaged.");
  });
});
