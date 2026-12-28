# Worktree hub

`just hub` puts every Kotoba worktree's version of the app in the browser,
so you can click through what an agent changed without opening a desktop
window per worktree (issue #300).

- **http://localhost:7000** has **dev → main** across the top, always,
  in one row: how many commits dev has that main lacks, `just promote` (or
  the promote PR and its checks), main's commit and the last release, and
  anything wrong (lands not pushed, GitHub not reachable). Click dev for
  its commits. Below it the other worktrees, by whose move it is, each
  with where its work is: **uncommitted**, **N commits not landed**, or
  **on dev / on main** (then it can be removed, and the page gives the
  `git worktree remove` command once its agent has stopped; a land does
  that by itself, except for what was still in use). A land is
  found by what the commits change (`git patch-id`) or, failing that, the
  commit subject, since a land or a squash merge makes a new commit.
  **Start & open** starts one and opens it in a new tab; for one that
  landed, **Open dev** (or main) comes first, since its work runs there.
  When the hub stops answering, a bar says so and the page dims. The right-hand
  side shows what it changed (like a PR on GitHub), its logs, and
  its data. A worktree branched off `dev` is compared with `dev`, so it
  shows only its own change; anything else is compared with main.
- **http://\<name\>.localhost:7000** is that worktree's app. Browsers send
  `*.localhost` to your own machine, so nothing needs setting up. The tab
  shows the worktree's name and its own coloured icon, and the pill in
  the bottom-left corner switches to another worktree.

**Crash screen** (on the hub page for a running worktree, and in the pill's
menu) opens that app at `/?crash`, which crashes it on purpose, so you can
look at the "Something went wrong" screen. Reload there brings the app back.
Only the dev server has it, not the released app
(`apps/web/src/dev/crashOnPurpose.tsx`).

**Bad scan** (in the same two places) opens that app at `/?bad-scan`, which
adds a short book full of words cut in two ("law yer"), so you can see what
Kotoba says about a bad scan: a message when it is added, and a line above
its text when you open it (under Uploads). Each time it is a new book and the
last one goes to the Trash, so a line you dismissed is there again.

**First start** (in the same two places) opens that app as a new user meets
it, at **http://first-start.\<name\>.localhost:7000**: the setup popup, then
"Where are your books?". Each time is a first time: it has an api of its own
on an empty data folder (`<state>/<name>/first-start/`), and the worktree's
library stays as it is. Nothing is downloaded: the worktree's own installer
(`apps/desktop/src/runtime.js`) runs against a stand-in for `uv`, so the
steps, texts and error screens are its own, in about 30 seconds. The bar in
the corner starts over, plays the setup after an update instead (someone who
has books already), finishes setup at once, closes and reopens Kotoba
halfway, or makes setup fail (no internet, disk full, no permission,
something else). The folder picker is a stand-in with a folder of test
books, an empty one and one that can't be read. Not in it: the GPU
downloads, and what comes before the app's window (the splash screen,
missing programs).

Ctrl-C stops the hub and everything it started.

## The phone app

**Phone** (on the hub page, next to a worktree's app buttons) opens
**http://\<name\>.localhost:7000/__hub/phone**: that worktree's phone app
on an Android emulator the hub runs, in the browser. Click to tap, drag to
swipe, the wheel scrolls, typing goes to the phone (Esc is Back), and
the phone's sound plays in the tab, so the phone voice can be heard (on
unless muted, with a volume slider for the tab; the browser starts it at
your first click). **Logs** opens the logs, with a button to copy them. Nothing is installed on a real phone (issue #343).

- **Start** builds the worktree's `apps/mobile` with `flutter run` (debug)
  and installs it as an app of its own, `app.kotoba.companion.hub_<name>`
  ("Kotoba \<name\>" in the launcher), so each worktree keeps its own phone
  data. The first build of a worktree takes a few minutes, later ones
  seconds. Saving a file in `apps/mobile/lib` hot-reloads it; **Rebuild**
  is for a change to `android/`, `pubspec.yaml` or native code.
- It is paired with the worktree's own desktop app on the hub (started if
  needed), so its library has the same test books. The desktop side is the
  worktree's `apps/desktop/scripts/phone-dev-server.js` on the hub's api,
  as `just mobile-linux` does with the real app; its identity is kept in
  `<state>/<name>/phone-desktop/`, so the pairing survives restarts.
- **Phone and desktop together**: the desktop app always runs in the
  background with the phone's, and **Open desktop** opens it in a tab. The
  other way round, the pill in the corner of a worktree's desktop app has
  **Phone**: it opens the phone page and starts the app. Each button goes
  back to a tab that is already open. **Phone in reach of the desktop**, off,
  cuts the two apart as leaving the house does; on again, they reconnect and
  sync. The desktop's own Phone panel (pairing, removing a phone, send to
  phone) is Electron only and isn't in the hub.
- **One worktree's app runs at a time**: the desktop side dials the phone
  on 127.0.0.1:47800-47803, where the hub passes it on into the emulator, so
  two would answer each other's desktops. Starting another stops the one before; both stay
  installed.
- **The emulator** is shared: an AVD of the hub's own in
  `<state>/_phone/avd` (Pixel 7, the newest Google APIs x86_64 image in the
  SDK, which has Google's text-to-speech), made on first use with the SDK's
  `avdmanager`. It boots in about 20 seconds when a phone page first starts
  an app, runs headless with software rendering (the host GPU path crashed
  with Flutter) and takes about 3 GB of memory; **Shut down emulator** on
  the page, or stopping the hub, ends it. Its console is on port 5580
  (`adb -s emulator-5580`) and its gRPC control (`grpc.mjs`: screen, touch,
  keys, sound) on 127.0.0.1:8580 with a token, `KOTOBA_HUB_EMULATOR_PORT`
  and `KOTOBA_HUB_GRPC_PORT` to change them.
- Needs the Android SDK (`ANDROID_HOME`, else `~/Android/Sdk`) with the
  emulator, platform-tools, cmdline-tools and a Google APIs x86_64 system
  image, Flutter on PATH, and KVM.
- **Logs** on the page has `flutter run`, `pub get`, the desktop side, setup
  (`npm ci` in `apps/desktop` on a worktree's first phone start) and the
  emulator. `flutter pub get` rewrites `pubspec.lock`'s SDK line with a
  newer local Flutter; the hub puts the file back when it was clean, so
  the worktree isn't left dirty.

A worktree branched before #343 can't be started on the phone (its
`phone-dev-server.js` has no `--api-port`, and its builds would all share
one app id): rebase it on dev.

## Agents: `scripts/hub/hub`

Agents put their worktree in front of the maintainer with one command, run
from inside the worktree:

```sh
scripts/hub/hub up --issue 300 \
  --title "Player bar: controls grouped, bookmark moved" \
  --summary "The player bar's buttons are in three groups now ..."
```

It starts the hub in the background, from the `dev` worktree, if it isn't running (log in
`~/.local/state/kotoba-hub/hub.log`), saves the **brief** (title and
summary), starts the worktree and prints its address once it answers.
A brief needs both: the hub refuses one without them.

On the hub page, the list shows only **Waiting on you** (a brief from
its agent; the page shows its summary) and **Agents working now**. A
worktree leaves the list as soon as its work is on dev (or main), even
while its agent is still working or its brief is still up. Everything else (work
not landed with nobody on it, landed worktrees, ones with nothing of
their own) is left out; the filter finds it.

**What changed** looks like a pull request on GitHub: the commits, then
each file as a card with its diff (line numbers, added and removed
lines), a **Viewed** box that folds it and is remembered until the file
changes again, and large or generated files folded to start with.

**`hub check`** opens the running worktree in a hidden browser and visits
every page (also in a narrow window), settings category and book, and a
book's menu and dialogs. It fails when one shows "Something went wrong", is
empty, throws an uncaught error or gets a 5xx from the api, and prints the
error and a screenshot. It changes nothing in the worktree's data. Run it
before telling the maintainer a change is ready. It needs Chromium.

Also: `hub status`, `hub down`, `hub list`, `hub serve` (the hub in the
foreground, as `just hub` does).

## main

**main** in the hub is the latest main from GitHub: the hub keeps its own
checkout of `origin/main` in `~/.local/state/kotoba-hub/checkouts/main` (a
git worktree, detached) and brings it to the newest commit whenever it
fetches (every 2 minutes, and with the refresh button on the page; the
open app reloads by itself). The shared engine runs its code too. The repo's own main
checkout is listed as **main-checkout**, as it is on disk, which can be
behind.

## dev

**dev** is the worktree that has the local `dev` integration branch checked
out (CLAUDE.md "Getting changes into main"): everything sessions have
landed with `scripts/dev-land.sh`, not on main yet. It's pinned at the top
with main, and it's compared with main. A land commits in
that worktree, so a running dev app picks the change up by itself (Vite
HMR, `uvicorn --reload`). A commit that adds a Python package or changes
`apps/web/package-lock.json` starts the worktree again by itself, which
installs them (a few seconds, longer for a big package); that goes for every worktree.

## What runs

For each started worktree:

- its **api**, `uvicorn --reload` on its own `apps/api` and `textpipe`
  source, using the desktop app's Python runtime in
  `~/.local/share/kotoba/runtime/` (open the desktop app once to get it, or
  set `KOTOBA_HUB_PYTHON`);
- its **Vite** dev server, with HMR, from its own `apps/web` (the first
  start runs `npm ci` there if needed). The hub wraps the worktree's
  `vite.config.ts` with its own port and HMR address. Components and CSS
  update in place; a change to a plain `.ts`/`.js` module (a store, the
  player runtime, the API client) reloads the page, because a hot-swapped
  store starts over empty and an open book would hang on "Opening…".

The hub proxies `<name>.localhost:7000` to them: `/api/*` to the api, the
rest (and the HMR websocket) to Vite. One **Kokoro engine**, run from the
main checkout's `engines/`, serves every worktree, except a branch that
changes `engines/kokoro` or `engines/common`: that one gets an engine of its
own. Python packages a branch adds to the api are installed in its own folder
(`api-packages.sh`), next to the installed app's runtime.

The other **voice models** (Kitten TTS, Zonos 3, VoxCPM2) are offered as in
the desktop app on Linux: download one in a worktree (from a book's Prepare dialog) and the hub
starts a shared engine for it (main's `engines/`, on the CPU), which
fetches the model into `~/.local/share/kotoba/models`. There is no on/off:
after that the engine runs only while some worktree needs it (a book being
prepared, a sample) and for 10 minutes after its last use
(`KOTOBA_ENGINE_IDLE_S` in the hub's environment changes that, for every
worktree's api), then stops until it is needed again. The hub does what the
desktop app's `apps/desktop/src/voicemodels.js` does: every 3 seconds it
asks each running api for `GET /api/engines/processes`. VoxCPM2 needs a
graphics card, so the api lists it as unavailable here, with that reason.

Briefs are in `~/.local/state/kotoba-hub/<name>/brief.json`.
Each worktree's data (library, settings) is its own, in
`~/.local/state/kotoba-hub/<name>/data/`. It starts with nine test books,
each taking a different path through the app: `samples/book.pdf` (*Dr
Jekyll and Mr Hyde*, a 50-page novel PDF), `paper.pdf` (a two-column paper),
`scanned.pdf` (OCR), `outline-images.epub` (TOC, pictures, footnote, table)
and `outline-plain.epub` (unmarked front matter), and for Language learning
`quijote-es.epub` with `quixote-en.epub` and `botchan-ja.epub` with
`botchan-en.epub` (the same chapters in two languages, paired). The phone app has
the same books, through its desktop side. The first start puts them
in `~/.local/state/kotoba-hub/<name>/library/` and makes that the
worktree's library folder; a test book that is new since then comes at the
next start, one you removed doesn't. The Data tab's "Reset to the test books"
empties it and the next start adds them again; it can also copy in your real library (`~/.local/share/kotoba/data`, a cheap
reflink copy on btrfs) or another worktree's. Logs and the generated Vite
config live next to it.

Ports: the hub 7000, the engine 7099, the voice model engines 7096-7098
(Kitten, Zonos, VoxCPM2), then two per worktree from 7100 (kept
the same between runs, in `slots.json`), and one from 9100 for its first start. `KOTOBA_HUB_PORT`,
`KOTOBA_HUB_PORT_BASE` and `KOTOBA_HUB_ENGINE_PORT` change them.

## What it doesn't do

- What only the Electron shell offers (`window.kotobaDesktop`): folder
  picker, phone pairing, updates, the overlay. The web app falls back as in
  any browser; for those, use the real app. First-run setup is played, not
  done (**First start** above).
- A change to another voice model's engine than Kokoro: those run main's
  code. Use `just dev-app` in that worktree.

The hub's pages share `hub.css` (colours, buttons, status dots, tabs, switch,
dialog), after the apps' atomic design (`docs/ui-atomic-design.md`): a page
has only its own layout, and another look is a variant in `hub.css`. A test
fails on copies.

Helpers are tested with `node --test scripts/hub/`.
