import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { useAsyncAction } from "./useAsyncAction";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let api: ReturnType<typeof useAsyncAction>;
function H() {
  api = useAsyncAction();
  return <div id="out">{`${api.pending}|${api.error ?? ""}`}</div>;
}

describe("useAsyncAction", () => {
  let root: Root;
  let container: HTMLDivElement;
  beforeEach(() => {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });
  afterEach(() => {
    container.remove();
  });
  const out = () => container.querySelector("#out")!.textContent;

  it("returns true and clears error on success", async () => {
    await act(async () => root.render(<H />));
    let ok = false;
    await act(async () => { ok = await api.run(async () => {}); });
    expect(ok).toBe(true);
    expect(out()).toBe("false|");
    act(() => root.unmount());
  });

  it("captures the error message, does not reject, and clears it on the next run", async () => {
    await act(async () => root.render(<H />));
    let ok = true;
    await act(async () => { ok = await api.run(async () => { throw new Error("boom"); }); });
    expect(ok).toBe(false);
    expect(out()).toBe("false|Error: boom");
    await act(async () => { await api.run(async () => {}); });
    expect(out()).toBe("false|");
    act(() => root.unmount());
  });

  it("is pending while running", async () => {
    await act(async () => root.render(<H />));
    let release!: () => void;
    let p!: Promise<boolean>;
    await act(async () => { p = api.run(() => new Promise<void>((r) => { release = r; })); });
    expect(out()).toBe("true|");
    await act(async () => { release(); await p; });
    expect(out()).toBe("false|");
    act(() => root.unmount());
  });

  it("ignores results after unmount", async () => {
    await act(async () => root.render(<H />));
    let release!: (e: Error) => void;
    let p!: Promise<boolean>;
    await act(async () => { p = api.run(() => new Promise<void>((_, rej) => { release = rej; })); });
    act(() => root.unmount());
    await expect((async () => { release(new Error("late")); return p; })()).resolves.toBe(false);
  });
});
