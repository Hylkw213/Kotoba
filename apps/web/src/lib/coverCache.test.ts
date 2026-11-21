import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { _resetCoverCache, getCachedCover, loadCover, prefetchCovers } from "./coverCache";

const U = (id: string, v: number) => `/api/docs/${id}/cover?v=${v}`;

beforeEach(() => {
  _resetCoverCache();
  let n = 0;
  URL.createObjectURL = vi.fn(() => `blob:${++n}`);
  URL.revokeObjectURL = vi.fn();
  vi.stubGlobal(
    "Image",
    class {
      src = "";
      decode() {
        return Promise.resolve();
      }
    },
  );
  vi.stubGlobal("fetch", vi.fn(async () => new Response(new Blob(["x"]), { status: 200 })));
});
afterEach(() => vi.unstubAllGlobals());

describe("coverCache", () => {
  it("dedupes concurrent requests and then hits synchronously", async () => {
    const [a, b] = await Promise.all([loadCover(U("a", 1)), loadCover(U("a", 1))]);
    expect(a).toBe(b);
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(getCachedCover(U("a", 1))).toBe(a);
    await loadCover(U("a", 1));
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it("revokes only a superseded version of the same doc", async () => {
    const old = await loadCover(U("a", 1));
    await loadCover(U("b", 1));
    await loadCover(U("a", 2));
    expect(URL.revokeObjectURL).toHaveBeenCalledTimes(1);
    expect(URL.revokeObjectURL).toHaveBeenCalledWith(old);
    expect(getCachedCover(U("a", 1))).toBeUndefined();
    expect(getCachedCover(U("b", 1))).toBeDefined();
  });

  it("rejects on HTTP error and does not cache the failure", async () => {
    (fetch as ReturnType<typeof vi.fn>).mockResolvedValueOnce(new Response("no", { status: 404 }));
    await expect(loadCover(U("a", 1))).rejects.toThrow();
    expect(getCachedCover(U("a", 1))).toBeUndefined();
    await expect(loadCover(U("a", 1))).resolves.toMatch(/^blob:/);
  });

  it("prefetchCovers loads everything, tolerates errors and bounds concurrency", async () => {
    let active = 0;
    let peak = 0;
    (fetch as ReturnType<typeof vi.fn>).mockImplementation(async (u: string) => {
      active++;
      peak = Math.max(peak, active);
      await new Promise((r) => setTimeout(r, 5));
      active--;
      return u.includes("/bad/") ? new Response("", { status: 404 }) : new Response(new Blob(["x"]));
    });
    const urls = Array.from({ length: 10 }, (_, i) => U(`d${i}`, 1)).concat(U("bad", 1));
    await prefetchCovers(urls, 3);
    expect(peak).toBeLessThanOrEqual(3);
    expect(getCachedCover(U("d9", 1))).toBeDefined();
    expect(getCachedCover(U("bad", 1))).toBeUndefined();
  });
});
