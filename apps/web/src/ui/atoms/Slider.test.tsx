import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Checkbox } from "./Checkbox";
import { Slider } from "./Slider";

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

describe("Slider", () => {
  it("fills the track to the value and reports numbers", () => {
    const onChange = vi.fn();
    act(() => root.render(<Slider label="Volume" valueText="50 percent" value={50} min={0} max={200} onChange={onChange} />));
    const wrap = container.querySelector<HTMLElement>(".ui-slider")!;
    expect(wrap.style.getPropertyValue("--pct")).toBe("25%");
    const input = wrap.querySelector<HTMLInputElement>('input[type="range"]')!;
    expect(input.getAttribute("aria-label")).toBe("Volume");
    expect(input.getAttribute("aria-valuetext")).toBe("50 percent");
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
    act(() => {
      setter.call(input, "120");
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(onChange).toHaveBeenCalledWith(120);
  });

  it("keeps the knob up while dragging or when asked to", () => {
    act(() => root.render(<Slider label="Speed" knob="always" dragging value={1} min={0} max={2} onChange={() => {}} />));
    expect(container.querySelector(".ui-slider")!.className).toBe("ui-slider ui-slider--knob ui-slider--dragging");
  });
});

describe("Checkbox", () => {
  it("reports checked and can be indeterminate", () => {
    const onChange = vi.fn();
    act(() => root.render(<Checkbox aria-label="Select all" checked={false} indeterminate onChange={onChange} />));
    const box = container.querySelector<HTMLInputElement>(".ui-checkbox")!;
    expect(box.indeterminate).toBe(true);
    act(() => box.click());
    expect(onChange).toHaveBeenCalledWith(true);
  });
});
