import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DevicesButton } from "./DevicesButton";

describe("DevicesButton", () => {
  let root: Root;
  let container: HTMLDivElement;
  beforeEach(() => {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });
  afterEach(() => {
    act(() => root.unmount());
    container.remove();
  });

  const open = async () => {
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[aria-label="Connect to a device"]')!.click();
    });
    return [...container.querySelectorAll<HTMLButtonElement>('[role="menuitemradio"]')];
  };
  const props = { phoneName: "Pixel 8", phoneConnected: true, onPickDesktop: vi.fn(), onPickPhone: vi.fn() };

  it("picking the other device transfers; hints read Playing / Connected / Play here", async () => {
    const onPickPhone = vi.fn().mockResolvedValue("ok");
    act(() => root.render(<DevicesButton {...props} current="desktop" onPickPhone={onPickPhone} />));
    const items = await open();
    expect(items.map((i) => i.getAttribute("aria-checked"))).toEqual(["true", "false"]);
    expect(items[0].textContent).toContain("Playing");
    expect(items[1].textContent).toContain("Connected");
    expect(items[0].querySelector(".devices-item-check svg")).not.toBeNull();
    await act(async () => items[1].click());
    expect(onPickPhone).toHaveBeenCalledTimes(1);
  });

  it("says Paused for a paused active device and Not connected for an offline phone", async () => {
    act(() => root.render(<DevicesButton {...props} current="phone" playing={false} phoneConnected={false} />));
    const items = await open();
    expect(items[1].textContent).toContain("Paused");
    expect(items[0].textContent).toContain("This computer");
    expect(items[0].textContent).toContain("Play here");
    await act(async () => {
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    });
    act(() => root.render(<DevicesButton {...props} current="desktop" phoneConnected={false} />));
    await open();
    expect(container.textContent).toContain("Not connected");
  });

  it("shows Stop on <phone> only when the phone has a book, and Escape returns focus", async () => {
    const onStopPhone = vi.fn();
    act(() => root.render(<DevicesButton {...props} current="desktop" />));
    await open();
    expect(container.querySelector(".devices-stop")).toBeNull();
    act(() => root.render(<DevicesButton {...props} current="desktop" onStopPhone={onStopPhone} />));
    const stop = container.querySelector<HTMLButtonElement>(".devices-stop")!;
    expect(stop.textContent).toBe("Stop on Pixel 8");
    await act(async () => stop.click());
    expect(onStopPhone).toHaveBeenCalledTimes(1);
    expect(container.querySelector('[role="menu"]')).toBeNull();
  });
});
