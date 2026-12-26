// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { InstallState, UpdatesBridge, VersionEntry } from "../lib/desktop";
import { VersionList } from "./VersionList";

const IDLE: InstallState = { phase: "idle", version: null, received: 0, total: 0, error: null, code: null, kind: "appimage", self: true };
const entry = (version: string, over: Partial<VersionEntry> = {}): VersionEntry => ({
  version,
  url: `https://github.com/Hylkw213/Kotoba/releases/tag/v${version}`,
  notes: `• in ${version}`,
  schema: 44,
  fit: "same",
  needsForce: false,
  installed: false,
  ...over,
});
const LIST = [
  entry("1.3.0", { schema: 46, fit: "newer" }),
  entry("1.2.0", { installed: true }),
  entry("1.1.0"),
  entry("1.0.0", { schema: 40, fit: "older", needsForce: true }),
];

let container: HTMLDivElement;
let root: Root;

function bridge(): UpdatesBridge {
  return {
    get: vi.fn(),
    check: vi.fn(),
    setWeekly: vi.fn(),
    onFound: () => () => {},
    versions: vi.fn(async () => ({ versions: LIST, librarySchema: 44 })),
    install: vi.fn(async (version: string) => ({ ...IDLE, phase: "backup" as const, version })),
  };
}

const buttons = () => [...container.querySelectorAll<HTMLButtonElement>("button")];
const named = (name: string) => buttons().filter((b) => b.textContent === name);
const row = (version: string) =>
  [...container.querySelectorAll<HTMLLIElement>(".settings-version")].find((li) =>
    li.querySelector(".settings-version-name")!.textContent!.endsWith(` ${version}`),
  )!;

async function show(b: UpdatesBridge, install: InstallState = IDLE) {
  await act(async () => root.render(<VersionList bridge={b} install={install} currentVersion="1.2.0" />));
}
function type(input: HTMLInputElement, value: string) {
  const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
  set.call(input, value);
  input.dispatchEvent(new Event("input", { bubbles: true }));
}

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});
afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

describe("VersionList", () => {
  it("asks GitHub only when asked, then lists every version newest first", async () => {
    const b = bridge();
    await show(b);
    expect(b.versions).not.toHaveBeenCalled();
    await act(async () => named("Show all versions")[0].click());
    expect(b.versions).toHaveBeenCalledOnce();
    const names = [...container.querySelectorAll(".settings-version-name")].map((n) => n.textContent);
    expect(names).toEqual(["Kotoba 1.3.0", "Kotoba 1.2.0", "Kotoba 1.1.0", "Kotoba 1.0.0"]);
    expect(row("1.2.0").textContent).toContain("Installed");
    expect(row("1.2.0").querySelector("button")).toBeNull();
    expect(row("1.1.0").textContent).toContain("in 1.1.0");
  });

  it("a version with the same or a newer format installs on a click", async () => {
    const b = bridge();
    await show(b);
    await act(async () => named("Show all versions")[0].click());
    await act(async () => row("1.1.0").querySelector("button")!.click());
    expect(b.install).toHaveBeenCalledWith("1.1.0");
  });

  it("shows the backup made before installing", async () => {
    const b = bridge();
    await show(b);
    await act(async () => named("Show all versions")[0].click());
    await show(b, { ...IDLE, phase: "backup", version: "1.1.0" });
    expect(row("1.1.0").textContent).toContain("Backing up your library");
  });

  it("an older library format: Install is greyed out, and forcing needs the typed version", async () => {
    const b = bridge();
    await show(b);
    await act(async () => named("Show all versions")[0].click());
    const old = row("1.0.0");
    expect(old.textContent).toContain("Uses an older library format");
    const install = [...old.querySelectorAll("button")].find((x) => x.textContent === "Install")!;
    expect(install.disabled).toBe(true);

    await act(async () => [...old.querySelectorAll("button")].find((x) => x.textContent === "Force install…")!.click());
    const warning = row("1.0.0").querySelector('[role="alertdialog"]')!;
    expect(warning.textContent).toContain("may be lost");
    expect(warning.textContent).toContain("may not open");
    expect(warning.textContent).toContain("Documents › Kotoba backups");
    expect(warning.textContent).toContain("install Kotoba 1.2.0 again");
    expect(warning.textContent).toContain("If 1.0.0 doesn't start, download 1.2.0 from");
    expect(warning.textContent).toContain("don't check it at all");

    const confirm = () => named("Force install 1.0.0")[0];
    const input = warning.querySelector<HTMLInputElement>("input")!;
    expect(confirm().disabled).toBe(true);
    for (const wrong of ["1.0", "1.0.0 ", "v1.0.0", "1.2.0"]) {
      await act(async () => type(input, wrong));
      expect(confirm().disabled).toBe(true);
    }
    expect(b.install).not.toHaveBeenCalled();
    await act(async () => type(input, "1.0.0"));
    expect(confirm().disabled).toBe(false);
    await act(async () => confirm().click());
    expect(b.install).toHaveBeenCalledWith("1.0.0", "1.0.0");
  });

  it("cancelling the warning goes back to the greyed-out Install", async () => {
    const b = bridge();
    await show(b);
    await act(async () => named("Show all versions")[0].click());
    await act(async () => [...row("1.0.0").querySelectorAll("button")].find((x) => x.textContent === "Force install…")!.click());
    await act(async () => [...row("1.0.0").querySelectorAll("button")].find((x) => x.textContent === "Cancel")!.click());
    expect(row("1.0.0").querySelector('[role="alertdialog"]')).toBeNull();
    expect(b.install).not.toHaveBeenCalled();
  });

  it("says when GitHub can't be reached", async () => {
    const b = { ...bridge(), versions: vi.fn(async () => ({ error: "Couldn't reach GitHub." })) };
    await show(b);
    await act(async () => named("Show all versions")[0].click());
    expect(container.querySelector('[role="alert"]')!.textContent).toBe("Couldn't reach GitHub.");
  });
});
