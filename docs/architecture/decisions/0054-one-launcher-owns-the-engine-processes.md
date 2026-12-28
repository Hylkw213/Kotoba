# 54. The api decides which engines run, one launcher runs them

Date: 2026-12-28

## Status

Accepted. Part 5 of #369; answers part 6 of #165. Builds on ADR 28, 36, 38
and 43.

## Summary

The api keeps deciding which engine processes should run. Starting and
stopping them stays outside the api, but in one place: `engines.js`, one loop
for every engine, that doesn't need Electron. The always-on server (#166) is
to run that same file instead of getting a launcher of its own.

## Context

The api knows what is needed: the queue, free video memory, which voice model
a book uses. The desktop app has the processes. Between them were two loops
that each asked the api something every 3 seconds: `scaler.js` for more
engines on one book, and `voicemodels.js` for the voice models. They had
their own names, back-off, timeouts and rules for the same processes. Which engines exist was
written down in three files, with Kokoro as an exception in each.

The server has no desktop app. In its proof of concept the engines are
containers with a fixed count, so it has no automatic scaling and no voice
models on demand.

## Options

1. **Leave it.** The server then needs a third version of the same logic
   (the worktree hub already has a small one).
2. **The api starts the engines itself.** No syncing any more, and the server
   gets it for free. But the api also restarts on its own: at every saved file
   in development, and under Docker after a crash. It would either take the
   engines down with it, and load every model again, or have to find and
   adopt processes it didn't start. It would also
   take over what works in the desktop app today: process groups, cleaning up
   after a crash, Windows (no signals, ports instead of sockets), log files
   and installing packages with `uv`. All of that would be written again in
   Python, and Electron would still need it for the api process.
3. **A separate supervisor program** that runs the api and the engines. Clean
   on paper, but one more process to install, start, update and clean up on
   every platform, for a job the app's main process already does.
4. **One launcher, outside the api, that doesn't need Electron.** The syncing
   stays, but in one loop with one request.

## Decision

Option 4.

- **The api decides, the launcher runs.** `GET /api/engines/processes` says
  everything the launcher needs in one answer: `engines` (which), `counts`
  (how many of each) and `sockets` (the ones the api uses now).
  `PUT /api/engines/{id}/pool` stays the way to report what runs, and
  `PUT /api/engines/packages` how far an install is. The api never starts,
  stops or signals a process.
- **One loop for every engine** (`apps/desktop/src/engines.js`), for voice
  models and extra processes alike. A started process answers before the api
  hears of it, and the api lets go of one before it is stopped. If the api
  forgot its list, it gets the launcher's before anything is stopped.
- **One list of engines** (`enginelist.js`): module, name, and whether the
  first process starts with the app. Kokoro's does, because without a voice
  the app can't work. That is its only special case, apart from its older
  process names (`engine`, `engine-2`), which logs and failure reports use.
- **Starting never blocks.** A model that takes a minute to start no longer
  keeps another engine from being stopped when video memory runs out.
- **No Electron in it.** The launcher gets everything passed in and runs
  under plain Node, like the server's phone service already does.
- **Engines somebody else runs keep working.** Under Docker Compose there is
  no launcher: the api uses the addresses it was given (`ENGINE_URL_<ID>`),
  and `sockets` leaves those out. The worktree hub reads only `engines`: it
  shares one engine between many apis, which is a different job.

## Consequences

- What the api and the launcher know can still differ for up to 3 seconds.
  Every step is safe to repeat, so the next round corrects it.
- The api can restart by itself (`--reload`) without losing a loaded model. In
  the installed app a crash of the api or of Kokoro's first process still
  shows the error screen, and Retry starts everything again, as before.
- The desktop app keeps its crash cleanup, Windows handling, logs and package
  installs as they are.
- **For the server (#166)**: run `engines.js` and `procs.js` under Node next
  to the phone service, with the api and the engines in the same container (or
  without containers), instead of one container per engine. A program in a
  container can't start other containers without control over all of Docker,
  which we don't want to give it. This is not built yet, and the proof of
  concept works without it.
- Windows still runs only Kokoro, one process. Voice models there need ports
  that are reported back, which `engines.js` doesn't do yet.
- Look at this again if the desktop app ever stops being Electron (ADR 31):
  then the launcher has to be rewritten anyway, and option 2 or 3 may win.

## Source

`apps/desktop/src/{engines,enginelist,enginepackages,procs}.js`,
`apps/api/app/services/{engine_scaler,voice_models}.py`,
`apps/api/app/routers/{engines,models}.py`
