import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { SpeedControl } from "./SpeedControl";
import { SPEED_MAX, clampSpeed, formatSpeedValue, speedSteps } from "../player/constants";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

describe("speed constants", () => {
  it("covers 0.5-3.5 in 0.05 steps and snaps to them", () => {
    const steps = speedSteps();
    expect(steps[0]).toBe(0.5);
    expect(steps[steps.length - 1]).toBe(3.5);
    expect(steps).toHaveLength(61);
    expect(clampSpeed(1.27)).toBe(1.25);
    expect(clampSpeed(9)).toBe(SPEED_MAX);
    expect(clampSpeed(0.1)).toBe(0.5);
    expect(formatSpeedValue(1)).toBe("1.0");
    expect(formatSpeedValue(1.05)).toBe("1.05");
    expect(formatSpeedValue(1.25)).toBe("1.25");
  });
});

describe("SpeedControl", () => {
  let container: HTMLDivElement;
  let root: Root;
  const onChange = vi.fn();
  beforeEach(() => {
    onChange.mockReset();
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });
  afterEach(() => {
    act(() => root.unmount());
    container.remove();
  });
  const click = (el: Element) =>
    act(() => {
      el.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });

  it("opens a popover with presets and nudge buttons", () => {
    act(() => root.render(<SpeedControl speed={1.25} onChange={onChange} />));
    const trigger = container.querySelector(".player-bar-speed")!;
    expect(trigger.textContent).toBe("1.25×");
    click(trigger);
    const chips = [...container.querySelectorAll(".player-bar-speed-presets .ui-segmented-option")];
    expect(chips.map((c) => c.textContent)).toEqual(["1.0×", "1.25×", "1.5×", "2.0×"]);
    expect(chips[1].querySelector("input")!.checked).toBe(true);
    click(chips[3].querySelector("input")!);
    expect(onChange).toHaveBeenLastCalledWith(2);
    click(container.querySelector('[aria-label="Faster"]')!);
    expect(onChange).toHaveBeenLastCalledWith(1.3);
    click(container.querySelector('[aria-label="Slower"]')!);
    expect(onChange).toHaveBeenLastCalledWith(1.2);
    const slider = container.querySelector<HTMLInputElement>('input[type="range"]')!;
    expect(slider.min).toBe("0.5");
    expect(slider.max).toBe("3.5");
    expect(slider.step).toBe("0.05");
  });
});
