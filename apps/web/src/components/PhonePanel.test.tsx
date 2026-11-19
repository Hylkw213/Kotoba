import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { PhoneBridge, PhoneDeviceStatus, PhoneStatusEvent } from "../lib/desktop";
import { PhonePanel } from "./PhonePanel";

let statusCb: ((e: PhoneStatusEvent) => void) | null = null;
const unsubscribe = vi.fn();
let devices: PhoneDeviceStatus[] = [];
let searching = false;
let bridge: PhoneBridge;

function makeBridge(): PhoneBridge {
  return {
    createPairing: vi.fn(async () => ({
      uri: "kotoba://pair",
      qrDataUrl: "data:image/png;base64,AAAA",
      expiresAt: Date.now() + 120_000,
    })),
    cancelPairing: vi.fn(async () => undefined),
    listDevices: vi.fn(async () => []),
    status: vi.fn(async () => ({ devices, searching })),
    sendToPhone: vi.fn(async () => ({ queued: true as const })),
    revokeDevice: vi.fn(async () => true),
    onStatus: vi.fn((cb) => {
      statusCb = cb;
      return unsubscribe;
    }),
  };
}

describe("PhonePanel", () => {
  let root: Root;
  let container: HTMLDivElement;

  const flush = () => act(async () => { await Promise.resolve(); });
  const click = (el: Element | null) =>
    act(async () => {
      el!.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    });
  const button = (label: string) =>
    [...container.querySelectorAll("button")].find(
      (b) => b.textContent === label || b.getAttribute("aria-label") === label,
    ) ?? null;

  beforeEach(() => {
    devices = [{ id: "d1", name: "Pixel 8", pairedAt: Date.now() - 1e6, lastSeenAt: Date.now() - 5 * 60_000, lastIp: "192.168.1.7", connected: false }];
    searching = false;
    statusCb = null;
    unsubscribe.mockReset();
    bridge = makeBridge();
    (window as unknown as { kotobaDesktop: unknown }).kotobaDesktop = { pickFolder: vi.fn(), phone: bridge };
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    delete (window as unknown as { kotobaDesktop?: unknown }).kotobaDesktop;
  });

  it("starts nothing on open, unsubscribes on unmount, shows no listening address", async () => {
    await act(async () => root.render(<PhonePanel onClose={() => {}} />));
    await flush();
    expect(bridge.status).toHaveBeenCalled();
    expect(container.querySelector('[role="dialog"]')).toBeTruthy();
    expect(container.textContent).not.toContain("Listening");
    act(() => root.unmount());
    expect(unsubscribe).toHaveBeenCalled();
    expect(bridge.cancelPairing).not.toHaveBeenCalled();
    root = createRoot(container);
  });

  it("lists devices and revokes only after inline confirm", async () => {
    await act(async () => root.render(<PhonePanel onClose={() => {}} />));
    await flush();
    expect(container.textContent).toContain("Pixel 8");
    expect(container.textContent).toContain("Not connected · last seen 5 min ago");
    expect(container.textContent).toContain("192.168.1.7");
    await click(button("Revoke Pixel 8"));
    expect(bridge.revokeDevice).not.toHaveBeenCalled();
    await click(button("Keep"));
    expect(button("Confirm revoke")).toBeNull();
    await click(button("Revoke Pixel 8"));
    await click(button("Confirm revoke"));
    expect(bridge.revokeDevice).toHaveBeenCalledWith("d1");
  });

  it("shows the QR, then returns to the list with a notice on paired", async () => {
    await act(async () => root.render(<PhonePanel onClose={() => {}} />));
    await flush();
    await click(button("Pair a new phone"));
    const img = container.querySelector<HTMLImageElement>("img.phone-qr")!;
    expect(img.getAttribute("src")).toBe("data:image/png;base64,AAAA");
    expect(img.alt).not.toBe("");
    expect(container.textContent).toContain("Expires in 2:00");
    expect(container.textContent).toContain("same Wi-Fi");
    expect(container.textContent).not.toContain("Looking for your phone");
    await act(async () => statusCb!({ type: "searching", active: true }));
    expect(container.textContent).toContain("Looking for your phone");
    await act(async () => {
      statusCb!({ type: "paired", device: { id: "d2", name: "Galaxy", pairedAt: 1, lastSeenAt: 1, lastIp: null, connected: true } });
    });
    expect(container.querySelector("img.phone-qr")).toBeNull();
    expect(container.querySelector('[role="status"]')!.textContent).toContain("Galaxy");
  });

  it("offers a new code once expired and cancels pairing on close", async () => {
    vi.useFakeTimers();
    try {
      await act(async () => root.render(<PhonePanel onClose={() => {}} />));
      await flush();
      await click(button("Pair a new phone"));
      await act(async () => { vi.advanceTimersByTime(121_000); });
      expect(container.textContent).toContain("expired");
      expect(button("New code")).toBeTruthy();
      act(() => root.unmount());
      expect(bridge.cancelPairing).toHaveBeenCalled();
      root = createRoot(container);
    } finally {
      vi.useRealTimers();
    }
  });

  it("shows connected phones and updates on connected events", async () => {
    await act(async () => root.render(<PhonePanel onClose={() => {}} />));
    await flush();
    devices = [{ ...devices[0], connected: true }];
    await act(async () => statusCb!({ type: "connected", deviceId: "d1" }));
    await flush();
    expect(container.textContent).toContain("Connected");
    expect(container.textContent).not.toContain("Not connected");
  });

  it("shows bridge errors", async () => {
    await act(async () => root.render(<PhonePanel onClose={() => {}} />));
    await flush();
    await act(async () => statusCb!({ type: "error", code: "x", message: "boom" }));
    expect(container.querySelector('[role="alert"]')!.textContent).toContain("boom");
  });

  it("has Not connecting help and no firewall talk", async () => {
    await act(async () => root.render(<PhonePanel onClose={() => {}} />));
    expect(container.textContent).toContain("Not connecting?");
    expect(container.textContent).toContain("same Wi-Fi");
    expect(container.textContent).not.toContain("ufw");
  });
});
