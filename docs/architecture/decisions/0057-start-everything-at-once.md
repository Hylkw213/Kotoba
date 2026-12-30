# 57. Start everything at once

Date: 2026-12-30

## Status

Accepted. Builds on ADR 28, 30 and 56; replaces the splash screen of ADR 25 at a
start that works.

## Summary

The window opens at once with the books of last time, while the api is still
starting. The splash screen is only for a start that fails.

## Context

What counts is the time from opening Kotoba to reading a book. After ADR 56
that was a row of steps, each waiting for the one before: Electron, the splash
screen, the check for ffmpeg and the like, the api, a second window, the list
of books, the book. Most of it was the api: about 0.7 seconds, of which Python
spent the larger part importing.

Two of the costs were easy to miss. An installed Kotoba can't write next to its
Python source, so Python compiled all of it again at every start. And every
start looked for a cover in every book that has none.

## Decision

1. **On Linux the api's Python starts together with Electron.** The packages'
   executable is a small shell script (`build/launcher.sh`) that starts both;
   Electron itself is `kotoba-audiobooks-app` next to it. That Python only
   loads the api's code and then waits on a private socket. Once the app knows
   that the folders and the runtime are fine, it sends the arguments and the
   environment, launch token included (`src/earlyapi.js`); before that nothing
   of the user's is touched. The script knows which Python from the last start
   that worked. When that isn't the right one, or anything else is amiss, the
   app starts the api itself, as it does on Windows and in dev mode, before
   Electron is ready.
   The check for the host programs comes once the books are there. On Windows
   and in a first run it still goes first.
2. **The window opens as soon as Electron can.** What the page asks the api
   waits in the scheme handler until the api answers; the page needn't know. If
   the start fails, the error screen takes the window's place.
3. **The page shows the library as it was** when Kotoba was last open
   (`lastLibrary.ts`, in localStorage), until the api's own answer replaces it.
   Only the list, the collections and the settings: never a book's text or the
   place in it, which must not be older than what the phone saved. Another build
   doesn't use it, as it may expect other fields.
4. **A book's text is asked for together with the book**, and the library's
   smaller questions wait while a book opens.
   What the window doesn't show at first comes after it: the code of Settings,
   the queue and the like (`later.tsx`), and the books further down the page
   (`firstBooks.ts`).
5. **`app/serve.py` starts the api on Linux too**, instead of uvicorn's own
   command: no garbage collection while importing, and without the parts of
   libraries that a server doesn't use. NumPy and num2words load when needed.
6. **Packages contain the compiled Python source.**
7. **Titles and covers of old books are brought up to date in the background**,
   five seconds after the start, and a book without a cover is remembered.
8. **Who owns every file is checked once** (`filesOwned` in settings.json), then
   only the folders themselves: files of another user came from the Docker
   version.

## Consequences

- Measured with the packaged app and 78 books, in a VM without a graphics
  card; the medians of nine starts of each version in turns (five for a file).
  Electron itself takes the first 0.8 s there, and nothing here changes that.

  | From opening Kotoba to | before | now |
  |---|---|---|
  | the books | 2.6 s | 1.2 s |
  | the text of a book, clicked at once | 2.8 s | 1.5 s |
  | the text of a file opened with Kotoba | 2.8 s | 1.3 s |

- Starting Python early saved about 0.2 to 0.3 s of the text. Loading less code
  saved a few thousandths: the page's time is mostly drawing.
- The api's exit code isn't known when it was started early: Kotoba isn't told.
- An AppArmor profile goes by the program's path: ours (`build/apparmor-profile.tpl`,
  Ubuntu) names both.
- No modules that read the environment when they are imported may be among what
  is loaded early; a test watches the ones known to.
- Nothing stays running when the window is closed. Ghostty opens faster still by
  keeping a process around; Kotoba doesn't want that (ADR 25).
- A book that was removed elsewhere can show for a moment.
- When a start fails, the window is there for a moment before the error.
- Whatever is imported at the top of a module of the api is paid at every
  start. `python -X importtime -c "import app.main"` shows it.

## Source

`apps/desktop/build/launcher.sh`, `apps/desktop/src/earlyapi.js`,
`apps/desktop/main.js`, `apps/desktop/src/scheme.js`, `apps/api/app/serve.py`,
`apps/web/src/lib/lastLibrary.ts`, `scripts/assemble-desktop-resources.sh`
