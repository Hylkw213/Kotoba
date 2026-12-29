import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { Document } from "../api/types";
import { useAudioStore } from "../store/audio";
import { useReaderStore } from "../store/reader";
import { useReadNextStore } from "../store/readNext";
import { NextBookToast } from "./NextBookToast";

const player = { openAndPlay: vi.fn(async () => true) };
vi.mock("../player/PlayerContext", () => ({ usePlayer: () => player }));

const [a, b] = ["a", "b"].map((id) => ({ id, title: `Book ${id}`, status: "ready" }) as unknown as Document);
let root: Root;
let box: HTMLDivElement;
beforeEach(() => {
  vi.useFakeTimers();
  box = document.body.appendChild(document.createElement("div"));
  root = createRoot(box);
  useReaderStore.setState({ documents: [a, b], currentDoc: a as never });
  useReadNextStore.setState({ ids: ["a", "b"] });
  useAudioStore.setState({ playbackState: "playing" });
  act(() => root.render(<NextBookToast />));
});
afterEach(() => {
  act(() => root.unmount());
  box.remove();
  vi.useRealTimers();
});
const state = (playbackState: "playing" | "ended") => act(() => useAudioStore.setState({ playbackState }));
const press = (name: string) => act(() => [...box.querySelectorAll("button")].find((x) => x.textContent === name)!.click());

it("offers the next book at the end, waits for an answer and plays it", () => {
  expect(box.textContent).toBe("");
  state("ended");
  act(() => void vi.advanceTimersByTime(600_000));
  expect(box.textContent).toContain("Next: Book b");
  expect(player.openAndPlay).not.toHaveBeenCalled();
  press("Play");
  expect(player.openAndPlay).toHaveBeenCalledWith("b");
  expect(box.textContent).toBe("");
});

it("goes away on Not now, and comes back the next time a book ends", () => {
  state("ended");
  press("Not now");
  expect(box.textContent).toBe("");
  state("playing");
  state("ended");
  expect(box.textContent).toContain("Next: Book b");
});
