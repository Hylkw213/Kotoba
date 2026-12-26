import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { VolumeControl } from "./VolumeControl";

(
  globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;

beforeEach(() => {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
});

describe("VolumeControl", () => {
  it("puts the slider in the popover wrapper a narrow bar opens", () => {
    act(() => root.render(<VolumeControl volume={0.5} onChange={() => {}} />));
    const slider = host.querySelector('input[aria-label="Volume"]');
    expect(slider?.closest(".player-bar-volume-pop")).not.toBeNull();
  });

  it("stays open while a drag is under way, until the pointer is released anywhere", () => {
    const onChange = vi.fn();
    act(() => root.render(<VolumeControl volume={0.5} onChange={onChange} />));
    const control = host.querySelector(".player-bar-volume")!;
    const slider = host.querySelector('input[aria-label="Volume"]')!;
    expect(control.classList.contains("is-dragging")).toBe(false);
    act(() => {
      slider.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true }));
    });
    expect(control.classList.contains("is-dragging")).toBe(true);
    act(() => {
      window.dispatchEvent(new PointerEvent("pointerup"));
    });
    expect(control.classList.contains("is-dragging")).toBe(false);
  });
});
