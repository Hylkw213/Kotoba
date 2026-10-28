import { act, createRef } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PanelDivider } from "./PanelDivider";
import { SIDEBAR_SIZE, type PanelSize } from "../lib/panelResize";

/** Fake layout: the flex row (container) holding the resizable panel
 * (left of the divider) and the divider itself. jsdom computes no layout
 * at all, so `getBoundingClientRect`/`clientWidth` are faked per test to
 * stand in for on-screen geometry — including how a re-render after
 * `onResize` would change the panel's rendered width. */
function Harness({
  size,
  onResize,
  onDragEnd,
  onCollapse,
  collapseBelow,
}: {
  onCollapse?: () => void;
  collapseBelow?: number;
  size: PanelSize;
  onResize: (px: number) => void;
  onDragEnd: (px: number) => void;
}) {
  const containerRef = createRef<HTMLDivElement>();
  const panelRef = createRef<HTMLDivElement>();
  return (
    <div ref={containerRef} data-testid="container">
      <div ref={panelRef} data-testid="panel" />
      <PanelDivider panelRef={panelRef} containerRef={containerRef} size={size} onResize={onResize} onDragEnd={onDragEnd} onCollapse={onCollapse} collapseBelow={collapseBelow} />
    </div>
  );
}

function fakeGeometry(
  container: HTMLElement,
  panel: HTMLElement,
  initialPanelWidth: number,
  containerWidth: number,
): { setPanelWidth: (px: number) => void } {
  let w = initialPanelWidth;
  const rect = () =>
    ({
      width: w,
      height: 0,
      top: 0,
      left: 0,
      right: w,
      bottom: 0,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    }) as DOMRect;
  panel.getBoundingClientRect = rect;
  Object.defineProperty(container, "clientWidth", { value: containerWidth, configurable: true });
  return { setPanelWidth: (px: number) => (w = px) };
}

function pointerAt(el: Element, type: string, x: number): void {
  act(() => {
    el.dispatchEvent(
      new PointerEvent(type, { bubbles: true, cancelable: true, clientX: x, pointerId: 1 }),
    );
  });
}

describe("PanelDivider", () => {
  let host: HTMLDivElement;
  let root: Root;
  let container: HTMLElement;
  let panel: HTMLElement;
  let divider: HTMLElement;
  type ResizeHandler = (px: number) => void;
  let onResize: ResizeHandler;
  let onDragEnd: ResizeHandler;

  beforeEach(() => {
    host = document.createElement("div");
    document.body.appendChild(host);
    root = createRoot(host);
    onResize = vi.fn<ResizeHandler>();
    onDragEnd = vi.fn<ResizeHandler>();
    act(() => {
      root.render(<Harness size={SIDEBAR_SIZE} onResize={onResize} onDragEnd={onDragEnd} />);
    });
    container = host.querySelector('[data-testid="container"]')!;
    panel = host.querySelector('[data-testid="panel"]')!;
    divider = host.querySelector(".panel-divider")!;
  });

  afterEach(() => {
    act(() => root.unmount());
    host.remove();
    document.body.classList.remove("is-resizing");
  });

  it("renders a vertical separator with a visible line", () => {
    expect(divider.getAttribute("role")).toBe("separator");
    expect(divider.getAttribute("aria-orientation")).toBe("vertical");
    expect(divider.querySelector(".panel-divider-line")).toBeTruthy();
  });

  it("dragging right resizes live, clamps at max, and reports the final width on release", () => {
    fakeGeometry(container, panel, 280, 1200);

    pointerAt(divider, "pointerdown", 100);
    expect(document.body.classList.contains("is-resizing")).toBe(true);
    expect(onResize).not.toHaveBeenCalled(); // down alone doesn't resize

    pointerAt(divider, "pointermove", 280); // +180 → 460 (inside bounds)
    expect(onResize).toHaveBeenLastCalledWith(460);

    pointerAt(divider, "pointermove", 500); // +400 → 680 → clamped to max 480
    expect(onResize).toHaveBeenLastCalledWith(480);

    pointerAt(divider, "pointerup", 500);
    expect(onDragEnd).toHaveBeenCalledTimes(1);
    expect(onDragEnd).toHaveBeenCalledWith(480);
    expect(document.body.classList.contains("is-resizing")).toBe(false);
  });

  it("dragging left clamps at the panel's min", () => {
    fakeGeometry(container, panel, 280, 1200);

    pointerAt(divider, "pointerdown", 100);
    pointerAt(divider, "pointermove", 20); // −80 → 200 → clamped to min 220
    expect(onResize).toHaveBeenLastCalledWith(SIDEBAR_SIZE.min);
    pointerAt(divider, "pointerup", 20);
    expect(onDragEnd).toHaveBeenCalledWith(SIDEBAR_SIZE.min);
  });

  it("on a narrow container the cap (container − minOther) wins over the absolute max, and can even drop the floor", () => {
    // 500px container: cap = 500 − 320 = 180, which is below the 220 min,
    // so every width clamps to exactly 180.
    fakeGeometry(container, panel, 280, 500);
    pointerAt(divider, "pointerdown", 0);
    pointerAt(divider, "pointermove", 50);
    expect(onResize).toHaveBeenLastCalledWith(180);
    pointerAt(divider, "pointermove", -50);
    expect(onResize).toHaveBeenLastCalledWith(180);
  });

  it("ignores moves that never started with a pointerdown", () => {
    fakeGeometry(container, panel, 280, 1200);
    pointerAt(divider, "pointermove", 300);
    expect(onResize).not.toHaveBeenCalled();
    expect(onDragEnd).not.toHaveBeenCalled();
  });

  it("ArrowRight / ArrowLeft step the width (Shift for a bigger step) and report it immediately", () => {
    const geo = fakeGeometry(container, panel, 280, 1200);

    act(() => {
      divider.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true, cancelable: true }));
    });
    expect(onResize).toHaveBeenLastCalledWith(295); // 280 + 15
    expect(onDragEnd).toHaveBeenLastCalledWith(295);

    geo.setPanelWidth(295); // stand in for the re-render
    act(() => {
      divider.dispatchEvent(
        new KeyboardEvent("keydown", { key: "ArrowLeft", shiftKey: true, bubbles: true, cancelable: true }),
      );
    });
    expect(onResize).toHaveBeenLastCalledWith(235); // 295 − 60
    expect(onDragEnd).toHaveBeenLastCalledWith(235);
  });

  it("ignores unrelated keys", () => {
    fakeGeometry(container, panel, 280, 1200);
    act(() => {
      divider.dispatchEvent(new KeyboardEvent("keydown", { key: "a", bubbles: true, cancelable: true }));
    });
    expect(onResize).not.toHaveBeenCalled();
    expect(onDragEnd).not.toHaveBeenCalled();
  });

  it("releasing below collapseBelow calls onCollapse instead of onDragEnd; above it, onDragEnd", () => {
    const onCollapse = vi.fn();
    act(() => {
      root.render(
        <Harness size={SIDEBAR_SIZE} onResize={onResize} onDragEnd={onDragEnd} onCollapse={onCollapse} collapseBelow={140} />,
      );
    });
    container = host.querySelector('[data-testid="container"]')!;
    panel = host.querySelector('[data-testid="panel"]')!;
    divider = host.querySelector(".panel-divider")!;
    fakeGeometry(container, panel, 280, 1200);

    pointerAt(divider, "pointerdown", 300);
    pointerAt(divider, "pointermove", 100); // raw 80, clamped live to min
    expect(onResize).toHaveBeenLastCalledWith(SIDEBAR_SIZE.min);
    pointerAt(divider, "pointerup", 100);
    expect(onCollapse).toHaveBeenCalledTimes(1);
    expect(onDragEnd).not.toHaveBeenCalled();

    pointerAt(divider, "pointerdown", 300);
    pointerAt(divider, "pointermove", 250); // raw 230
    pointerAt(divider, "pointerup", 250);
    expect(onCollapse).toHaveBeenCalledTimes(1);
    expect(onDragEnd).toHaveBeenCalledWith(230);
  });
});
