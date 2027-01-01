# 61. The library as files in its own folder

Date: 2027-01-01

## Status

Accepted. Adds to ADR 55, which chose a command over files.

## Summary

Collections, book details and reading settings are also JSON
files in `.kotoba` in the library folder, with a skill for coding agents. An edit
there counts in the app, and a change in the app is written back.

## Context

The `kotoba` command of ADR 55 talks to the running app over a unix socket. The
user runs Claude Code in a sandbox, a virtual machine that sees only the folder
it was started in: no socket, no command, no skill. They want to open a sandbox in
the folder with their books and say "make collections of these", as Omarchy is
changed through its config files. A shared folder is the one thing both sides have.

ADR 55 turned files down because the app changes the same things.

## Decision

- **The database stays the truth; the files are a view that can be edited**
  (`services/library_files.py`). `library_files.seen` keeps what both said when
  they were last the same. What differs from it in a file is the user's edit, and
  only that is applied, to what the app has now. So both sides can change
  different things, also while Kotoba is closed. Books are kept by id there, so an
  edit still fits after a file was renamed.
- **Three files**, so a mistake in one doesn't stop the others. All of a file
  counts, or nothing: half of an agent's plan is worse than a message.
  `status.json` has the message, where the agent can read it.
- **The skill is in the folder too**, `.kotoba/skill`, with a link from
  `.claude/skills`, the only place Claude Code looks. The link is made once.
- **Looked at every 3 seconds**, only while the switch is on. File events don't
  arrive from a network share.
- **On by default**, also after an update: asking an agent in the folder should
  just work. A switch turns it off. Whoever can write in the folder can change
  these things, so only what can be changed back is in the files: no deleting books, no folders,
  nothing about this computer. Kotoba refuses links that lead out of the folder,
  or a program in a sandbox could have it write elsewhere.
- **A folder seen for the first time adds its collections** to those in the app.
  After a restored backup the app's side wins, or the restore would be undone.
- **Titles and settings don't go from one computer to another**, or opening a
  shared folder on a second one would undo the corrections made on the first.
  `written_by` in `books.json` and `settings.json` says which Kotoba wrote it and
  exactly what. What another one wrote is left there and is no edit; what is
  changed in it after that is.
- **An empty folder is left alone** while Kotoba has books in it: that is what a
  share that isn't mounted looks like. Files written there would be out of date
  the next time, and undo what was done since.
- **The phone isn't part of this.** Its collections are its own.

## Other ways

- **Folders as collections**: a book can be in several collections, and the
  files would have to move (ADR 52 is the other direction).
- **The command over the network**: a port open to other machines, against ADR 30.
- **Only files, no database**: every write in the app would depend on a folder
  that can be on a share that doesn't answer.

## Consequences

- Every library folder gets a `.kotoba` and a `.claude` folder. In one that can't
  be written to, Settings says so and nothing else changes.
- Two computers that share a folder follow each other's collections. A book one
  of them has in its Trash leaves its collections on both, and putting it back in
  one on the other computer is a mistake in the file on the first.
- While books are being read in, changes in the app are written every half minute.
- Going back to a folder used before brings back collections deleted since.
- Uploads have no file in the folder, so they aren't in these files.

## Source

`apps/api/app/services/library_files.py`, `apps/api/app/library_skill.md`
