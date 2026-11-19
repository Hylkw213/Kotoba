import { act } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";
import { ErrorBoundary } from "./ErrorBoundary";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function Boom(): never {
  throw new Error("kaboom");
}

describe("ErrorBoundary", () => {
  it("shows the message and a Reload button when a child throws", async () => {
    const spy = vi.spyOn(console, "error").mockImplementation(() => {});
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);
    await act(async () => root.render(<ErrorBoundary><Boom /></ErrorBoundary>));
    expect(container.textContent).toContain("Something went wrong");
    expect(container.textContent).toContain("kaboom");
    expect(container.querySelector("button")?.textContent).toBe("Reload");
    expect(spy.mock.calls.some((c) => c[0] === "Unhandled render error:")).toBe(true);
    act(() => root.unmount());
    container.remove();
    spy.mockRestore();
  });
});
