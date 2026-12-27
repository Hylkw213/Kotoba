import { act } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";
import { ErrorBoundary, readableStack } from "./ErrorBoundary";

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

  it("copies the error", async () => {
    const spy = vi.spyOn(console, "error").mockImplementation(() => {});
    const writeText = vi.fn(async (_text: string) => {});
    vi.stubGlobal("navigator", { ...navigator, clipboard: { writeText } });
    const container = document.createElement("div");
    const root = createRoot(container);
    await act(async () => root.render(<ErrorBoundary><Boom /></ErrorBoundary>));
    const copy = container.querySelectorAll("button")[1];
    expect(copy.textContent).toBe("Copy error");
    await act(async () => copy.click());
    expect(writeText.mock.calls[0][0]).toMatch(/^Kotoba crashed: kaboom\n\n/);
    expect(copy.textContent).toBe("Copied");
    act(() => root.unmount());
    vi.unstubAllGlobals();
    spy.mockRestore();
  });

  it("shows a stack without the addresses every line repeats", () => {
    const at = "http://x.localhost:7000";
    const error = new Error("nope");
    error.stack = `App@${at}/src/App.tsx?t=179:689:44\nrender@${at}/@fs/home/me/cache/deps/react-dom_client.js?v=50c8:4419:37`;
    expect(readableStack(error, "\n    at App\n", at)).toBe(
      "App@src/App.tsx:689:44\nrender@react-dom_client.js:4419:37\n\nComponent stack:\nat App",
    );
    error.stack = `Error: nope\n    at App (${at}/src/App.tsx:689:44)`;
    expect(readableStack(error, "", at)).toBe("at App (src/App.tsx:689:44)");
  });
});
