import { describe, expect, it } from "vitest";
import {
  BOOK_CACHE_PREFIX,
  SHELL_CACHE_PREFIX,
  bookAudioCacheName,
  bookCacheName,
  isBookCacheName,
  isShellCacheName,
  isStaleShellCacheName,
  shellCacheName,
} from "./cacheKeys";

describe("cacheKeys", () => {
  it("names the shell cache with the build id baked in", () => {
    expect(shellCacheName("abc123")).toBe("shell-vabc123");
  });

  it("names a book's JSON cache and its audio cache distinctly", () => {
    expect(bookCacheName("doc-1")).toBe("book-doc-1");
    expect(bookAudioCacheName("doc-1")).toBe("book-doc-1-audio");
    expect(bookCacheName("doc-1")).not.toBe(bookAudioCacheName("doc-1"));
  });

  describe("isShellCacheName / isStaleShellCacheName", () => {
    it("recognizes shell caches and only shell caches", () => {
      expect(isShellCacheName("shell-vabc123")).toBe(true);
      expect(isShellCacheName("shell-vXYZ")).toBe(true);
      expect(isShellCacheName("book-doc-1")).toBe(false);
      expect(isShellCacheName("book-doc-1-audio")).toBe(false);
      expect(isShellCacheName("something-unrelated")).toBe(false);
    });

    it("treats only the CURRENT build's shell cache as non-stale", () => {
      expect(isStaleShellCacheName("shell-vold", "new")).toBe(true);
      expect(isStaleShellCacheName("shell-vnew", "new")).toBe(false);
      // A non-shell name is never "stale" under this predicate -- it's
      // simply not a shell cache at all, which is a different question
      // (`isShellCacheName`'s) that `sw.ts`'s sweep never needs to ask
      // about a `book-*` name in the first place.
      expect(isStaleShellCacheName("book-doc-1", "new")).toBe(false);
    });
  });

  // The single property this whole naming scheme exists to guarantee:
  // NO docId, however adversarial, can produce a book cache name that
  // `isShellCacheName`/`isStaleShellCacheName` would mistake for a shell
  // cache -- because `bookCacheName`/`bookAudioCacheName` always prefix
  // with `book-` FIRST, and `book-` and `shell-` share no leading
  // character. See `cacheKeys.ts`'s file comment.
  describe("the book/shell prefixes can never collide, for any docId", () => {
    const adversarialDocIds = [
      "shell-evil",
      "shell-vabc123", // looks exactly like a real shell cache name once prefixed
      "",
      "shell-",
      SHELL_CACHE_PREFIX,
      BOOK_CACHE_PREFIX,
      "doc-be5806d1d796",
    ];

    it.each(adversarialDocIds)("bookCacheName(%j) is never mistaken for a shell cache", (docId) => {
      const name = bookCacheName(docId);
      expect(isShellCacheName(name)).toBe(false);
      expect(isStaleShellCacheName(name, "anything")).toBe(false);
      expect(isBookCacheName(name)).toBe(true);
    });

    it.each(adversarialDocIds)("bookAudioCacheName(%j) is never mistaken for a shell cache", (docId) => {
      const name = bookAudioCacheName(docId);
      expect(isShellCacheName(name)).toBe(false);
      expect(isStaleShellCacheName(name, "anything")).toBe(false);
      expect(isBookCacheName(name)).toBe(true);
    });
  });

  it("isBookCacheName does not match a shell cache", () => {
    expect(isBookCacheName("shell-vabc123")).toBe(false);
  });
});
