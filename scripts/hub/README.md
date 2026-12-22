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
  `git worktree remove` command once its agent has stopped). A land is
  found by what the commits change (`git patch-id`) or, failing that, the
  commit subject, since a land or a squash merge makes a new commit.
  **Start & open** starts one and opens it in a new tab; for one that
  landed, **Open dev** (or main) comes first, since its work runs there.
  When the hub stops answering, a bar says so and the page dims. The right-hand
  side shows what it changed (click a file for its diff), its logs, and
  its data. A worktree branched off `dev` is compared with `dev`, so it
  shows only its own change; anything else is compared with main.
- **http://\<name\>.localhost:7000** is that worktree's app. Browsers send
  `*.localhost` to your own machine, so nothing needs setting up. The tab
  shows the worktree's name and its own coloured icon, and the pill in
  the bottom-left corner switches to another worktree.

Ctrl-C stops the hub and everything it started.

## Agents: `scripts/hub/hub`

Agents put their worktree in front of the maintainer with one command, run
from inside the worktree:

```sh
scripts/hub/hub up --issue 300 \
  --title "Player bar: controls grouped, bookmark moved" \
  --summary "The player bar's buttons are in three groups now ..." \
  --test "Play a book: the bar shows ... in this order" \
  --test "Set a sleep timer: the ring counts down ..."
```

It starts the hub in the background if it isn't running (log in
`~/.local/state/kotoba-hub/hub.log`), saves the **brief** (title, summary,
steps to try), starts the worktree and prints its address once it answers.
A brief needs all three: the hub refuses one without them.

On the hub page, the list shows only **Waiting on you** (a brief from
its agent; the page shows its summary) and **Agents working now**. A
worktree leaves the list as soon as its work is on dev (or main), even
while its agent is still working or its brief is still up. Everything else (work
not landed with nobody on it, landed worktrees, ones with nothing of
their own) is left out; the filter finds it. The page gives no verdict
any more; `scripts/hub/hub feedback` only returns one given before.

**What changed** looks like a pull request on GitHub: the commits, then
each file as a card with its diff (line numbers, added and removed
lines), a **Viewed** box that folds it and is remembered until the file
changes again, and large or generated files folded to start with.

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
HMR, `uvicorn --reload`).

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
main checkout's `engines/`, serves every worktree.

Briefs and verdicts are in `~/.local/state/kotoba-hub/<name>/brief.json`.
Each worktree's data (library, settings) is its own, in
`~/.local/state/kotoba-hub/<name>/data/`. It starts with one test book:
the first start puts `samples/book.pdf` (*Dr Jekyll and Mr Hyde*) in
`~/.local/state/kotoba-hub/<name>/library/` and makes that the worktree's
library folder, once. The Data tab's "Reset to the test book" empties it
and the next start adds the book again; it can also copy in your real library (`~/.local/share/kotoba/data`, a cheap
reflink copy on btrfs) or another worktree's. Logs and the generated Vite
config live next to it.

Ports: the hub 7000, the engine 7099, then two per worktree from 7100 (kept
the same between runs, in `slots.json`). `KOTOBA_HUB_PORT`,
`KOTOBA_HUB_PORT_BASE` and `KOTOBA_HUB_ENGINE_PORT` change them.

## What it doesn't do

- The phone app.
- What only the Electron shell offers (`window.kotobaDesktop`): folder
  picker, phone pairing, updates, the overlay, first-run setup. The web app
  falls back as in any browser; for those, use the real app.
- An engine change in a worktree: the shared engine runs main's code.
  Use `just dev-app` in that worktree.
- A worktree whose api needs Python packages the runtime doesn't have yet
  (a new dependency) won't start: see its api log.

Helpers are tested with `node --test scripts/hub/`.
