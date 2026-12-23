import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Chip } from "../atoms/Chip";
import { SegmentedControl } from "./SegmentedControl";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});
afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

describe("SegmentedControl", () => {
  it("is a radio group of real radios by default", () => {
    const onChange = vi.fn();
    act(() =>
      root.render(
        <SegmentedControl label="Format" value="m4b" options={[["m4b", "M4B"], ["mp3", "MP3"]]} onChange={onChange} />,
      ),
    );
    const group = container.querySelector('[role="radiogroup"]')!;
    expect(group.getAttribute("aria-label")).toBe("Format");
    const radios = [...container.querySelectorAll<HTMLInputElement>('input[type="radio"]')];
    expect(radios.map((r) => r.checked)).toEqual([true, false]);
    expect(radios[0].name).toBe(radios[1].name);
    expect(container.querySelector(".ui-segmented-option--selected")!.textContent).toBe("M4B");
    act(() => radios[1].click());
    expect(onChange).toHaveBeenCalledWith("mp3");
  });

  it("disables every choice at once", () => {
    act(() =>
      root.render(<SegmentedControl label="F" value="a" disabled options={[["a", "A"], ["b", "B"]]} onChange={() => {}} />),
    );
    expect([...container.querySelectorAll("input")].every((r) => r.disabled)).toBe(true);
  });

  it("as tabs, is a tablist of buttons with aria-selected", () => {
    const onChange = vi.fn();
    act(() =>
      root.render(
        <SegmentedControl kind="tabs" label="How to listen" value="read" options={[["listen", "Listen"], ["read", "Read"]]} onChange={onChange} />,
      ),
    );
    const tabs = [...container.querySelectorAll<HTMLButtonElement>('[role="tablist"] [role="tab"]')];
    expect(tabs.map((t) => t.getAttribute("aria-selected"))).toEqual(["false", "true"]);
    act(() => tabs[0].click());
    expect(onChange).toHaveBeenCalledWith("listen");
  });
});

describe("Chip", () => {
  it("says whether it is on with aria-pressed, or aria-selected as a tab, and shows a count", () => {
    act(() =>
      root.render(
        <>
          <Chip selected count={5}>All</Chip>
          <Chip role="tab" selected={false}>Kokoro</Chip>
          <Chip dashed>Manage</Chip>
        </>,
      ),
    );
    const [all, tab, manage] = [...container.querySelectorAll("button")];
    expect(all.getAttribute("aria-pressed")).toBe("true");
    expect(all.querySelector(".ui-chip-count")!.textContent).toBe("5");
    expect(all.className).toContain("ui-chip--selected");
    expect(tab.getAttribute("aria-selected")).toBe("false");
    expect(tab.hasAttribute("aria-pressed")).toBe(false);
    expect(manage.hasAttribute("aria-pressed")).toBe(false);
    expect(manage.className).toContain("ui-chip--dashed");
  });
});
