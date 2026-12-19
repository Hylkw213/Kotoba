import { act, useRef } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Block } from "../api/types";
import { BLOCK_INDEX_ATTR, useBlockWindow } from "./useBlockWindow";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const N = 4;
const blocks: Block[] = Array.from({ length: N }, (_, i) => ({
  id: `b${i}`, chapter_id: "c1", kind: "text", page: 1, skippable: false, text: `Block ${i}.`,
  char_start: i * 20, char_end: i * 20 + 8, sentences: [],
}));

// Fake layout: block i's wrapper top is i * pitch(), the column spans all N.
let pitch = () => 100;
let renders = 0;
const origRect = HTMLElement.prototype.getBoundingClientRect;

function rectFor(top: number, bottom: number): DOMRect {
  return { top, bottom, left: 0, right: 0, width: 0, height: bottom - top, x: 0, y: top, toJSON() {} } as DOMRect;
}

const LAYOUT = { key: "normal", textScale: 1, lineHeight: 1.65 };

function Harness() {
  renders++;
  const ref = useRef<HTMLDivElement>(null);
  const win = useBlockWindow(blocks, [], ref, "c1", false, LAYOUT);
  const shown: number[] = [];
  for (const [a, b] of win.intervals) for (let i = a; i <= b; i++) shown.push(i);
  return (
    <div className="reader-column-wrap">
      <div ref={ref}>
        {shown.map((i) => (
          <div key={i} {...{ [BLOCK_INDEX_ATTR]: i }}><p>{blocks[i].text}</p></div>
        ))}
      </div>
    </div>
  );
}

describe("useBlockWindow measuring", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    renders = 0;
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
      const bi = this.getAttribute(BLOCK_INDEX_ATTR);
      if (bi !== null) return rectFor(Number(bi) * pitch(), Number(bi) * pitch() + pitch());
      if (this.parentElement?.className === "reader-column-wrap" || this.className === "reader-column-wrap") {
        return this.className === "reader-column-wrap" ? rectFor(0, 1000) : rectFor(0, N * pitch());
      }
      return origRect.call(this);
    });
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    vi.restoreAllMocks();
  });

  it("survives measurements that flip by 1px on every pass (no update-depth crash)", async () => {
    // Every render sees a different pitch, so each pass "changes".
    pitch = () => (renders % 2 ? 100 : 101);
    await act(async () => root.render(<Harness />));
    expect(container.querySelectorAll(`[${BLOCK_INDEX_ATTR}]`).length).toBe(N);
    // 8 guarded bumps plus the surrounding renders, nowhere near React's 50.
    expect(renders).toBeLessThan(30);
  });

  it("flushes a suppressed bump once the frame fires", async () => {
    const frames: FrameRequestCallback[] = [];
    vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => frames.push(cb));
    vi.stubGlobal("cancelAnimationFrame", () => {});
    pitch = () => (renders % 2 ? 100 : 101);
    await act(async () => root.render(<Harness />));
    expect(frames.length).toBe(1);
    const before = renders;
    await act(async () => frames.shift()!(0));
    expect(renders).toBeGreaterThan(before); // the pending bump re-rendered
    vi.unstubAllGlobals();
  });

  it("schedules a frame again after a StrictMode-style unmount/remount of the effects", async () => {
    const frames = new Map<number, FrameRequestCallback>();
    let nextId = 1;
    vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
      frames.set(nextId, cb);
      return nextId++;
    });
    // A real cancel: the cleanup's cancelled frame must not count.
    vi.stubGlobal("cancelAnimationFrame", (id: number) => { frames.delete(id); });
    pitch = () => (renders % 2 ? 100 : 101);
    const { StrictMode } = await import("react");
    await act(async () => root.render(<StrictMode><Harness /></StrictMode>));
    // Before the fix the stale non-null ref blocked rescheduling after the
    // simulated unmount, leaving no live frame to reset the bump counter.
    expect(frames.size).toBeGreaterThan(0);
    vi.unstubAllGlobals();
  });

  it("takes stable fractional measurements as-is and settles", async () => {
    pitch = () => 87.3;
    await act(async () => root.render(<Harness />));
    const after = renders;
    // One measure bump, then the measured heights match the model.
    expect(after).toBeLessThanOrEqual(4);
    await act(async () => root.render(<Harness />));
    expect(renders - after).toBe(1); // just the explicit re-render, no bump
  });
});
