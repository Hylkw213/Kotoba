import { expect, it } from "vitest";
import { PACE_ORDER, PACES, turtleSpeed } from "./pacing";

it("each pace is faster than the one before it", () => {
  const speeds = PACE_ORDER.map((p) => PACES[p].speed);
  expect(speeds).toEqual([...speeds].sort((a, b) => a - b));
});

it("the turtle is slower than the book is read, but never too slow to follow", () => {
  expect([turtleSpeed("slow", 1), turtleSpeed("slower", 1)]).toEqual([0.7, 0.5]);
  expect(turtleSpeed("slow", 1.5)).toBe(0.7);
  expect(turtleSpeed("slow", 0.75)).toBeLessThan(0.75);
  expect(turtleSpeed("slower", 0.6)).toBe(0.4);
});
