import { describe, expect, it } from "vitest";
import { createReadingPlace } from "./readingPlace";

/** Plays a reader: each step stays `s` seconds after moving to `top`.
 * Returns the saved place at the end, looked at once a second. `end`: the last
 * sentence, on screen with the 1400 characters before it. */
function read(steps: [top: number, s: number][], saved = 0, end: number | null = null): number {
  const place = createReadingPlace();
  let now = 0;
  for (const [top, s] of steps) {
    for (let i = 0; i < s; i++) {
      now += 1000;
      saved = place.look(top, saved, now, end !== null && top >= end - 1400 ? end : null) ?? saved;
    }
  }
  return saved;
}

describe("createReadingPlace", () => {
  it("follows someone who reads on, screen by screen or line by line", () => {
    expect(read([[0, 60], [1400, 60], [2800, 60]])).toBe(2800);
    expect(read(Array.from({ length: 40 }, (_, i) => [i * 100, 5] as [number, number]))).toBe(3900);
  });

  it("keeps the place while they only look ahead", () => {
    expect(read([[0, 60], [1400, 1], [2800, 1], [4200, 1], [5600, 1], [7000, 10]])).toBe(0);
    expect(read([[0, 5], [90_000, 60], [91_000, 60]])).toBe(0); // the notes at the back
    expect(read([[0, 600], [20_000, 60]])).toBe(0); // however long they were away first
  });

  it("keeps the place while they look something up earlier in the book, or scroll back a little", () => {
    expect(read([[50_000, 5], [1000, 60], [2000, 60]], 50_000)).toBe(50_000);
    expect(read([[50_000, 30], [49_000, 30], [49_500, 30]], 50_000)).toBe(50_000);
  });

  it("doesn't take back a place that came from the phone", () => {
    const place = createReadingPlace();
    let now = 0;
    const look = (top: number, saved: number) => place.look(top, saved, (now += 1000));
    for (let i = 0; i < 20; i++) look(0, 0);
    let saved = 0;
    for (let i = 0; i < 20; i++) saved = look(1400, saved) ?? saved;
    expect(saved).toBe(1400);
    for (let i = 0; i < 60; i++) expect(look(1400, 200)).toBeNull(); // read again from 200 there
    // Reading on here from then on counts.
    saved = 200;
    for (let top = 1500; top < 8000; top += 1400) for (let i = 0; i < 60; i++) saved = look(top, saved) ?? saved;
    expect(saved).toBe(7100);
  });

  it("goes on when the place it said wasn't taken (a skipped caption)", () => {
    const place = createReadingPlace();
    let now = 0;
    const look = (top: number) => place.look(top, 50_000, (now += 1000));
    for (let top = 0; top <= 4000; top += 1000) for (let i = 0; i < 60; i++) look(top);
    look(4100);
    look(4100);
    expect(look(4100)).toBe(4100);
  });

  it("goes along with someone who really reads on somewhere else", () => {
    expect(read([[0, 5], [90_000, 60], [91_500, 60], [93_000, 70], [94_000, 30]])).toBe(94_000);
    expect(read([[50_000, 5], [0, 60], [1500, 60], [3000, 70]], 50_000)).toBe(3000);
  });

  it("picks up again after looking ahead and coming back", () => {
    expect(read([[0, 30], [30_000, 5], [0, 30], [1200, 30]])).toBe(1200);
  });

  it("starts over after a reset", () => {
    const place = createReadingPlace();
    for (let t = 1; t <= 60; t++) place.look(0, 0, t * 1000);
    place.reset();
    expect(place.look(500, 0, 61_000)).toBe(null);
    for (let t = 62; t < 70; t++) expect(place.look(600, 0, t * 1000)).toBe(null);
  });

  it("gets to the end on the last screen, once there was time to read it", () => {
    expect(read([[7000, 30], [8400, 20]], 7000, 9800)).toBe(8400);
    expect(read([[7000, 30], [8400, 40]], 7000, 9800)).toBe(9800);
    expect(read([[0, 10]], 0, 1000)).toBe(0); // a text of one screen
    expect(read([[0, 20]], 0, 1000)).toBe(1000);
    expect(read([[0, 5], [90_000, 60]], 0, 91_000)).toBe(0); // a look at how it ends
    expect(read([[7000, 30], [8400, 40], [7000, 60]], 7000, 9800)).toBe(9800); // and back up a little
  });
});
