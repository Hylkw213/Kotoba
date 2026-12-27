import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { server } from "../lib/server";
import { describeEvent } from "./ServerSetting";
import { ServerSignIn } from "./ServerSignIn";

let container: HTMLDivElement;
let root: Root;
const done = vi.fn();

beforeEach(() => {
  container = document.body.appendChild(document.createElement("div"));
  root = createRoot(container);
});
afterEach(() => {
  act(() => root.unmount());
  container.remove();
  vi.restoreAllMocks();
  done.mockClear();
});

function type(id: string, value: string) {
  const input = container.querySelector<HTMLInputElement>(`#${id}`)!;
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, value);
  act(() => void input.dispatchEvent(new Event("input", { bubbles: true })));
}
const submit = () => act(async () => void container.querySelector("form")!.requestSubmit());
const error = () => container.querySelector('[role="alert"]')?.textContent;

describe("an always-on server's sign-in page", () => {
  it("says why the password was refused, and opens the app after the right one", async () => {
    act(() => root.render(<ServerSignIn setup={false} onDone={done} />));
    const signIn = vi.spyOn(server, "signIn").mockRejectedValueOnce(new Error("Wrong password.")).mockResolvedValueOnce();
    await submit();
    expect(signIn).not.toHaveBeenCalled();
    type("server-password", "nope");
    await submit();
    expect(error()).toBe("Wrong password.");
    expect(done).not.toHaveBeenCalled();
    type("server-password", "correct horse");
    await submit();
    expect(done).toHaveBeenCalled();
  });

  it("sets the first password with the code, typed the same twice", async () => {
    act(() => root.render(<ServerSignIn setup onDone={done} />));
    const setUp = vi.spyOn(server, "setUp").mockResolvedValue();
    type("server-code", "ABCD-EFGH");
    type("server-password", "correct horse");
    type("server-password-again", "correct hose");
    await submit();
    expect(error()).toMatch(/aren't the same/);
    type("server-password-again", "correct horse");
    await submit();
    expect(setUp).toHaveBeenCalledWith("ABCD-EFGH", "correct horse");
    expect(done).toHaveBeenCalled();
  });
});

it("the activity list names phones, and leaves out what says nothing", () => {
  const at = "2026-12-27T00:00:00Z";
  expect(describeEvent({ at, type: "connected", deviceId: "a" }, () => "Pixel")).toBe("Pixel connected");
  expect(describeEvent({ at, type: "searching" }, () => "")).toBeNull();
});
