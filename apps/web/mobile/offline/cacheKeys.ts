/**
 * Cache Storage naming/versioning -- PURE (no `caches`/`self`/DOM access
 * at all, just string construction), per the M7 plan's "Storage design".
 *
 * There are exactly three kinds of cache this whole offline system ever
 * opens, and the naming scheme is deliberately engineered so the most
 * dangerous possible bug -- a deploy's cache sweep eating a downloaded
 * book -- is *structurally* impossible, not just unlikely:
 *
 *   - `shell-v{BUILD_ID}`         the app shell (index.html + hashed
 *                                 `/assets/*`). One build's worth. Deleted
 *                                 wholesale on the NEXT deploy's `activate`.
 *   - `book-{docId}`              a downloaded book's `Document`/text/
 *                                 chunks JSON. Survives every deploy.
 *   - `book-{docId}-audio`        that same book's chunk `.opus`+`.json`
 *                                 pairs, kept in a separate cache so a
 *                                 coverage check (M7.4) can enumerate audio
 *                                 entries without wading through JSON ones.
 *                                 Also survives every deploy.
 *
 * `sw.ts`'s `activate` handler sweeps stale caches with a bare
 * `name.startsWith(SHELL_CACHE_PREFIX)` filter (see `isShellCacheName`
 * below) -- never version-number arithmetic ("is this shell version older
 * than the current one?"), because a bug in THAT kind of math is exactly
 * the kind of off-by-one that could eat a `book-*` cache instead of just a
 * stale `shell-*` one. A prefix check can't make that mistake: every
 * `book-*` name is constructed here with the OWN separate `book-` prefix
 * (see `bookCacheName`/`bookAudioCacheName`), which shares no leading
 * substring with `shell-` no matter what `docId` a book has -- including a
 * pathological `docId` that itself starts with the literal text "shell-"
 * (`bookCacheName("shell-evil")` is `"book-shell-evil"`, which still does
 * NOT start with `"shell-"`). `cacheKeys.test.ts` asserts exactly this.
 */

/** Every app-shell cache this SW ever creates starts with this prefix, and
 * NOTHING else does -- see the file comment for why that's the whole
 * safety property the deploy story depends on. */
export const SHELL_CACHE_PREFIX = "shell-";

/** Every per-book (non-audio) cache starts with this prefix. */
export const BOOK_CACHE_PREFIX = "book-";

/** Suffix appended to a book's own cache name to get its audio cache name. */
const BOOK_AUDIO_CACHE_SUFFIX = "-audio";

/** The current build's app-shell cache name. `buildId` is `__BUILD_ID__`
 * (see `sw.ts`'s file comment and `types.d.ts`) -- a fresh value baked in
 * by every deploy, so every deploy gets its own shell cache and the old
 * one becomes "stale" (see `isStaleShellCacheName`) the moment the new
 * worker activates. */
export function shellCacheName(buildId: string): string {
  return `${SHELL_CACHE_PREFIX}v${buildId}`;
}

/** True for ANY shell cache, current or stale -- the structural allowlist
 * `activate`'s sweep filters on. Deliberately does not know about
 * `buildId` at all: telling "current" from "stale" is `isStaleShellCacheName`'s
 * job, kept separate so this predicate alone is trivially safe to widen
 * the sweep with (it can only ever match names built by `shellCacheName`,
 * never a `book-*` name -- see the file comment). */
export function isShellCacheName(name: string): boolean {
  return name.startsWith(SHELL_CACHE_PREFIX);
}

/** True for a shell cache that is NOT this build's -- i.e. safe to delete
 * on `activate`. Equivalent to `isShellCacheName(name) && name !== shellCacheName(currentBuildId)`,
 * spelled out here once so `sw.ts`'s sweep reads as one call instead of
 * re-deriving the comparison inline. */
export function isStaleShellCacheName(name: string, currentBuildId: string): boolean {
  return isShellCacheName(name) && name !== shellCacheName(currentBuildId);
}

/** A downloaded book's non-audio cache: the `Document`, `/text`, `/chunks`
 * JSON (kilobytes -- see the plan's "Storage design"), plus (M7.2's own
 * routing, see `routes.ts`) its `/cover` and `/images/*`. */
export function bookCacheName(docId: string): string {
  return `${BOOK_CACHE_PREFIX}${docId}`;
}

/** That same book's chunk audio (`.opus` + `.json` sidecars), kept apart
 * from `bookCacheName` -- see the file comment for why. */
export function bookAudioCacheName(docId: string): string {
  return `${BOOK_CACHE_PREFIX}${docId}${BOOK_AUDIO_CACHE_SUFFIX}`;
}

/** True for ANY per-book cache, audio or not -- used only by tests/tooling
 * that want to assert "this sweep left every book cache alone"; `sw.ts`'s
 * `activate` sweep itself never needs to recognize a `book-*` name at all,
 * which is the point (see the file comment). */
export function isBookCacheName(name: string): boolean {
  return name.startsWith(BOOK_CACHE_PREFIX);
}

/** Cache holding the last successful `GET /api/docs` response, so the
 * library still lists books with the radio off. Deliberately NOT a
 * `book-` cache: it holds no book content, and the activate sweep's
 * prefix allowlist must keep treating `book-*` as the only protected
 * family. */
export const LIBRARY_CACHE_NAME = "library-v1";
