import { act } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";
import { ShellActionsContext, useShellActions } from "./shellActions";

function Probe({ onValue }: { onValue: (v: ReturnType<typeof useShellActions>) => void }) {
  onValue(useShellActions());
  return null;
}

describe("ShellActions context", () => {
  it("is null outside the shell", () => {
    const seen = vi.fn();
    const el = document.createElement("div");
    const root = createRoot(el);
    act(() => root.render(<Probe onValue={seen} />));
    expect(seen).toHaveBeenLastCalledWith(null);
    act(() => root.unmount());
  });

  it("hands descendants openGeneration", () => {
    const openGeneration = vi.fn();
    let value: ReturnType<typeof useShellActions> = null;
    const el = document.createElement("div");
    const root = createRoot(el);
    act(() =>
      root.render(
        <ShellActionsContext.Provider value={{ openGeneration }}>
          <Probe onValue={(v) => (value = v)} />
        </ShellActionsContext.Provider>,
      ),
    );
    value!.openGeneration();
    expect(openGeneration).toHaveBeenCalledTimes(1);
    act(() => root.unmount());
  });
});
