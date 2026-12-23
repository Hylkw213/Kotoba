import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { Icon } from "../icons";
import { ProgressRing } from "./ProgressRing";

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

describe("ProgressRing", () => {
  it("fills to the fraction, names itself when given a label, and turns into a check when done", () => {
    act(() => root.render(<ProgressRing fraction={0.5} label="Preparing, 50%" />));
    const svg = container.querySelector("svg")!;
    expect(svg.getAttribute("role")).toBe("img");
    expect(svg.getAttribute("aria-label")).toBe("Preparing, 50%");
    const [filled, total] = svg.querySelector(".ui-progress-ring-fill")!.getAttribute("stroke-dasharray")!.split(" ").map(Number);
    expect(filled / total).toBeCloseTo(0.5);

    act(() => root.render(<ProgressRing fraction={1} doneCheck />));
    expect(container.querySelector(".ui-progress-ring-check")).not.toBeNull();
    expect(container.querySelector("svg")!.getAttribute("aria-hidden")).toBe("true");
  });
});

describe("Icon", () => {
  it("draws in currentColor, hidden from screen readers", () => {
    act(() =>
      root.render(
        <Icon size={20} grid={24} weight={2}>
          <path d="M0 0" />
        </Icon>,
      ),
    );
    const svg = container.querySelector("svg")!;
    expect(svg.getAttribute("viewBox")).toBe("0 0 24 24");
    expect(svg.getAttribute("stroke")).toBe("currentColor");
    expect(svg.getAttribute("stroke-width")).toBe("2");
    expect(svg.getAttribute("aria-hidden")).toBe("true");
  });
});
