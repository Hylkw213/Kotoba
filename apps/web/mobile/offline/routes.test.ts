import { describe, expect, it } from "vitest";
import {
  NETWORK_BYPASS_PARAM,
  NETWORK_TIMEOUT_MS,
  classifyRequest,
  markForNetworkBypass,
  synthesizeAudioMiss,
  synthesizeBookJsonMiss,
  synthesizeDocMiss,
  synthesizeFailFast,
  type RequestDescriptor,
} from "./routes";

const ORIGIN = "https://build-host.example.ts.net";

/** Builds a `RequestDescriptor` for a same-origin GET, the common case
 * below -- individual tests override only what they're testing. */
function get(path: string, overrides: Partial<RequestDescriptor> = {}): RequestDescriptor {
  return {
    url: `${ORIGIN}${path}`,
    method: "GET",
    mode: "cors",
    accept: "",
    ...overrides,
  };
}

function classify(req: RequestDescriptor) {
  return classifyRequest(req, ORIGIN);
}

describe("audio: .webm (M10.3)", () => {
  // An unmatched audio request is classified `bypass`, which offline means an
  // ordinary failed fetch -- and Prefetcher treats that as transient and
  // retries silently forever with nothing on screen. Matching .webm is what
  // routes it to the synthesized 410 that surfaces a real error instead.
  it("classifies a .webm chunk as audio, like .opus", () => {
    const r = classify(get("/api/docs/doc-1/audio/chunk-00007.webm?e=kokoro&v=af_heart&s=1.0"));
    expect(r.kind).toBe("audio");
    expect(classify(get("/api/docs/doc-1/audio/chunk-00007.opus?e=kokoro&v=af_heart&s=1.0")).kind).toBe("audio");
  });
});

describe("docs-list", () => {
  it("classifies GET /api/docs as docs-list, and leaves sub-paths alone", () => {
    expect(classify(get("/api/docs")).kind).toBe("docs-list");
    expect(classify(get("/api/docs/trash")).kind).not.toBe("docs-list");
    expect(classify(get("/api/docs/doc-1")).kind).toBe("doc");
  });
});

describe("classifyRequest", () => {
  // --- Same-origin only: the header rule that must never be beaten by a
  // catch-all further down the table. ---
  describe("cross-origin", () => {
    it("bypasses ANY cross-origin request, regardless of path or mode", () => {
      expect(classify(get("/api/docs/doc-1", { url: "https://evil.example/api/docs/doc-1" }))).toEqual({
        kind: "bypass",
        reason: "cross-origin",
      });
      expect(
        classify(get("/", { url: "https://evil.example/", mode: "navigate" })),
      ).toEqual({ kind: "bypass", reason: "cross-origin" });
      expect(
        classify(
          get("/api/docs/doc-1/audio/c1.opus", {
            url: "https://evil.example/api/docs/doc-1/audio/c1.opus?e=kokoro&v=af&s=1.0",
          }),
        ),
      ).toEqual({ kind: "bypass", reason: "cross-origin" });
    });
  });

  // --- SSE: never intercepted, checked before every other rule. ---
  describe("SSE", () => {
    it("bypasses any request with an event-stream Accept header", () => {
      expect(classify(get("/api/events", { accept: "text/event-stream" }))).toEqual({
        kind: "bypass",
        reason: "sse",
      });
      expect(classify(get("/api/docs/doc-1/events", { accept: "text/event-stream" }))).toEqual({
        kind: "bypass",
        reason: "sse",
      });
    });

    it("is case-insensitive and tolerates a compound Accept header", () => {
      expect(classify(get("/api/events", { accept: "TEXT/EVENT-STREAM" }))).toEqual({
        kind: "bypass",
        reason: "sse",
      });
      expect(
        classify(get("/api/events", { accept: "text/event-stream, application/json" })),
      ).toEqual({ kind: "bypass", reason: "sse" });
    });
  });

  // --- Navigations: cache-first shell, regardless of path. ---
  describe("navigations", () => {
    it("routes any navigate-mode request to the shell, regardless of path", () => {
      expect(classify(get("/", { mode: "navigate" }))).toEqual({ kind: "shell-navigate" });
      // The hash never reaches the network, but even the pathname itself
      // being something else must still hit the shell -- there is no
      // server-side route for it to have gone to instead.
      expect(classify(get("/some/other/path", { mode: "navigate" }))).toEqual({ kind: "shell-navigate" });
    });
  });

  // --- Non-GET, same-origin, not navigate/SSE: everything mutating,
  // EXCEPT the one exception below (PUT .../position). ---
  describe("mutating requests (uploads, exports, settings, engine control)", () => {
    it.each(["POST", "PUT", "DELETE", "PATCH"])("bypasses a same-origin %s as uncategorized", (method) => {
      expect(classify(get("/api/docs", { method }))).toEqual({ kind: "bypass", reason: "uncategorized" });
      expect(classify(get("/api/engines/kokoro/load", { method }))).toEqual({
        kind: "bypass",
        reason: "uncategorized",
      });
    });

    it.each(["POST", "DELETE", "PATCH"])(
      "bypasses a same-origin %s to /api/docs/{id}/position as uncategorized -- only PUT is intercepted",
      (method) => {
        expect(classify(get("/api/docs/doc-1/position", { method }))).toEqual({
          kind: "bypass",
          reason: "uncategorized",
        });
      },
    );
  });

  // --- PUT /api/docs/{id}/position: the one mutating endpoint this SW
  // intercepts -- see routes.ts's "position" Strategy variant and the
  // plan's non-negotiable #4. ---
  describe("PUT /api/docs/{id}/position", () => {
    it("routes to the position strategy, capturing docId", () => {
      expect(classify(get("/api/docs/doc-1/position", { method: "PUT" }))).toEqual({
        kind: "position",
        docId: "doc-1",
      });
    });

    it("a GET to the same path has no route (falls through to uncategorized) -- there is no GET .../position endpoint", () => {
      expect(classify(get("/api/docs/doc-1/position"))).toEqual({ kind: "bypass", reason: "uncategorized" });
    });

    it("does not confuse a docId that itself contains 'position' as a substring with the /position suffix", () => {
      expect(classify(get("/api/docs/doc-position-1", { method: "PUT" }))).toEqual({
        kind: "bypass",
        reason: "uncategorized",
      });
    });
  });

  // --- /assets/* : cache-first, fall through to network on a genuine miss. ---
  describe("/assets/*", () => {
    it("routes hashed asset requests to shell-asset", () => {
      expect(classify(get("/assets/index-abc123.js"))).toEqual({ kind: "shell-asset" });
      expect(classify(get("/assets/index-abc123.css"))).toEqual({ kind: "shell-asset" });
    });
  });

  // --- Audio: cache-first, full URL (incl. query) as key, synthesized 410 on miss. ---
  describe("audio chunks", () => {
    it("routes .opus and .json chunk requests, capturing docId/chunkId", () => {
      expect(classify(get("/api/docs/doc-1/audio/chunk-7.opus?e=kokoro&v=af_heart&s=1.0"))).toEqual({
        kind: "audio",
        docId: "doc-1",
        chunkId: "chunk-7",
      });
      expect(classify(get("/api/docs/doc-1/audio/chunk-7.json?e=kokoro&v=af_heart&s=1.0"))).toEqual({
        kind: "audio",
        docId: "doc-1",
        chunkId: "chunk-7",
      });
    });

    it("does not treat /audio/durations as a chunk request", () => {
      expect(classify(get("/api/docs/doc-1/audio/durations?e=kokoro&v=af_heart"))).toEqual({
        kind: "fail-fast",
      });
    });

    it("synthesizes a 410 with the Prefetcher-compatible body shape on a cache miss", () => {
      const { status, body } = synthesizeAudioMiss();
      expect(status).toBe(410);
      // `Prefetcher.ts::_fetchAndDecode` reads `body.error` as a string
      // on a 410 and feeds it straight to `onFailed` -- this is the exact
      // contract it depends on. `status: "failed"` matches the real API's
      // shape (`_not_ready_response` in `routers/audio.py`) field-for-
      // field, but the `error` text is deliberately offline-distinguishable
      // (never "synthesis failed", the real server's wording).
      expect(body.status).toBe("failed");
      expect(typeof body.error).toBe("string");
      expect(body.error).not.toBe("synthesis failed");
      expect(body.error.toLowerCase()).toContain("offline");
    });
  });

  // --- GET /api/docs/{id} exactly: network-first w/ short timeout, cache fallback. ---
  describe("GET /api/docs/{id}", () => {
    it("routes the exact single-document path", () => {
      expect(classify(get("/api/docs/doc-be5806d1d796"))).toEqual({
        kind: "doc",
        docId: "doc-be5806d1d796",
      });
    });

    it("does NOT treat the bare list as a single document", () => {
      // It is its own strategy now (network-first + cached snapshot), not
      // a document and not a bypass -- an offline library that claims you
      // own no books is worse than a stale one.
      expect(classify(get("/api/docs"))).toEqual({ kind: "docs-list" });
    });

    it("does NOT treat /api/docs/trash as docId='trash'", () => {
      expect(classify(get("/api/docs/trash"))).toEqual({ kind: "bypass", reason: "uncategorized" });
    });

    it("exposes a sane, bounded network timeout", () => {
      expect(NETWORK_TIMEOUT_MS).toBeGreaterThan(0);
      // Comfortably under the shortest offline-relevant poll interval
      // (useJobProgress's 2s SSE-fallback poll) so a timed-out attempt
      // has settled before the next tick fires.
      expect(NETWORK_TIMEOUT_MS).toBeLessThan(10_000);
    });

    it("synthesizes a 404 with an ApiError-compatible body on total miss", () => {
      const { status, body } = synthesizeDocMiss("doc-1");
      expect(status).toBe(404);
      expect(typeof body.detail).toBe("string");
    });
  });

  // --- /text and /chunks: cache-only, synthesized 404 JSON on miss. ---
  describe("GET /api/docs/{id}/text and /chunks", () => {
    it("routes both to book-json with the right resource tag", () => {
      expect(classify(get("/api/docs/doc-1/text"))).toEqual({
        kind: "book-json",
        docId: "doc-1",
        resource: "text",
      });
      expect(classify(get("/api/docs/doc-1/chunks"))).toEqual({
        kind: "book-json",
        docId: "doc-1",
        resource: "chunks",
      });
    });

    it("synthesizes a 404 JSON body on a miss", () => {
      expect(synthesizeBookJsonMiss("text")).toEqual({
        status: 404,
        body: { detail: "text not downloaded for this document" },
      });
      expect(synthesizeBookJsonMiss("chunks")).toEqual({
        status: 404,
        body: { detail: "chunks not downloaded for this document" },
      });
    });
  });

  // --- /cover and /images/{name}: cache-first, else real network, no synthesis. ---
  describe("GET /api/docs/{id}/cover and /images/{name}", () => {
    it("routes both to book-asset with the right resource tag", () => {
      expect(classify(get("/api/docs/doc-1/cover"))).toEqual({
        kind: "book-asset",
        docId: "doc-1",
        resource: "cover",
      });
      expect(classify(get("/api/docs/doc-1/images/fig-3.png"))).toEqual({
        kind: "book-asset",
        docId: "doc-1",
        resource: "image",
      });
    });
  });

  // --- The fail-fast group: GET /api/gpu, /api/jobs/{id}, /api/docs/{id}/synthesis, /audio/durations. ---
  describe("fail-fast endpoints", () => {
    it("routes GET /api/gpu", () => {
      expect(classify(get("/api/gpu"))).toEqual({ kind: "fail-fast" });
    });

    it("routes GET /api/jobs/{id}", () => {
      expect(classify(get("/api/jobs/job-42"))).toEqual({ kind: "fail-fast" });
    });

    it("routes GET /api/docs/{id}/synthesis (progress), but not its POST siblings", () => {
      expect(classify(get("/api/docs/doc-1/synthesis"))).toEqual({ kind: "fail-fast" });
      expect(classify(get("/api/docs/doc-1/synthesis", { method: "POST" }))).toEqual({
        kind: "bypass",
        reason: "uncategorized",
      });
      // /priority, /pause, /resume are distinct paths -- not `.../synthesis`
      // exactly -- so they fall to the ordinary same-origin-GET catch-all
      // (in practice they're POST-only on the real API, so a GET to them
      // never happens, but the router must not accidentally fail-fast a
      // path it doesn't actually own).
      expect(classify(get("/api/docs/doc-1/synthesis/priority"))).toEqual({
        kind: "bypass",
        reason: "uncategorized",
      });
    });

    it("routes GET /api/docs/{id}/audio/durations", () => {
      expect(classify(get("/api/docs/doc-1/audio/durations"))).toEqual({ kind: "fail-fast" });
    });

    it("synthesizes an immediate failure body distinct from the audio 410", () => {
      const { status, body } = synthesizeFailFast();
      expect(status).toBe(503);
      expect(typeof body.detail).toBe("string");
    });
  });

  // --- Everything else: untouched, exactly today's behavior. ---
  describe("everything else (uploads, exports, settings, engine control, unlisted GETs)", () => {
    it.each([
      "/api/settings",
      "/api/health",
      "/api/engines",
      "/api/engines/kokoro/voices/af_heart/preview.opus",
      "/api/docs/doc-1/exports",
      "/api/library/background-synthesis",
    ])("bypasses GET %s as uncategorized", (path) => {
      expect(classify(get(path))).toEqual({ kind: "bypass", reason: "uncategorized" });
    });
  });

  // --- M7.4's network-reach escape hatch. ---
  describe("download bypass marker", () => {
    it("routes a marked audio URL to bypass instead of cache-only 'audio'", () => {
      const path = "/api/docs/doc-1/audio/c1.opus?e=kokoro&v=af_heart&s=1.0";
      // Sanity: unmarked, this is "audio" (cache-only, never bypass).
      expect(classify(get(path))).toEqual({ kind: "audio", docId: "doc-1", chunkId: "c1" });
      expect(classify(get(markForNetworkBypass(path)))).toEqual({ kind: "bypass", reason: "download" });
    });

    it("routes a marked chunks/text URL to bypass instead of cache-only 'book-json'", () => {
      expect(classify(get("/api/docs/doc-1/chunks"))).toEqual({
        kind: "book-json",
        docId: "doc-1",
        resource: "chunks",
      });
      expect(classify(get(markForNetworkBypass("/api/docs/doc-1/chunks")))).toEqual({
        kind: "bypass",
        reason: "download",
      });
      expect(classify(get(markForNetworkBypass("/api/docs/doc-1/text")))).toEqual({
        kind: "bypass",
        reason: "download",
      });
    });

    it("appends to an existing query string rather than clobbering it", () => {
      const marked = markForNetworkBypass("/api/docs/doc-1/audio/c1.opus?e=kokoro&v=af_heart&s=1.0");
      const url = new URL(`${ORIGIN}${marked}`);
      expect(url.searchParams.get("e")).toBe("kokoro");
      expect(url.searchParams.get("v")).toBe("af_heart");
      expect(url.searchParams.get("s")).toBe("1.0");
      expect(url.searchParams.get(NETWORK_BYPASS_PARAM)).toBe("1");
    });

    it("still bypasses cross-origin even if it happens to carry the marker", () => {
      expect(
        classify(
          get("/api/docs/doc-1", { url: `https://evil.example/api/docs/doc-1?${NETWORK_BYPASS_PARAM}=1` }),
        ),
      ).toEqual({ kind: "bypass", reason: "cross-origin" });
    });

    it("takes priority over every other route, not just audio/book-json", () => {
      expect(classify(get(markForNetworkBypass("/api/docs/doc-1")))).toEqual({
        kind: "bypass",
        reason: "download",
      });
      expect(classify(get(markForNetworkBypass("/assets/index.js")))).toEqual({
        kind: "bypass",
        reason: "download",
      });
      expect(classify(get(markForNetworkBypass("/api/gpu")))).toEqual({ kind: "bypass", reason: "download" });
    });
  });
});
