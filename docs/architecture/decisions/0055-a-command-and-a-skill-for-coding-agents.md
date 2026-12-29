# 55. A command and a skill for coding agents

Date: 2026-12-29

## Status

Accepted. Builds on ADR 29 and 30.

## Summary

Coding agents such as Claude Code change Kotoba with a `kotoba` command, and
learn how from a skill that ships with the app. The command reaches the app
over a socket of its own that lets through only a short list of actions. Both
are installed with the app. Looking things up always works; changing them needs
one value in a file.

## Context

The user wants to say "put these books in a collection" or "change this
setting" in a Claude Code session, the way Omarchy lets an agent change the
desktop: plain files, one command, and a skill. The api can do all of it, but
nothing outside the app can reach it: the launch token is new at every start
and never leaves the main process (ADR 29, 30).

## Options

1. **An MCP server.** Works in apps without a terminal too, but is one more
   thing to set up per agent, and of no use to the user or a script.
2. **Hand out the launch token.** Little work, and gives every program that
   finds it everything: deleting books, restoring a backup, stopping the app.
3. **Settings in a file the agent edits.** Good for settings, not for
   collections and books, which are rows that the app and the phone change too.
4. **A command, a skill, and a socket with a list of allowed actions.**

## Decision

Option 4.

- **`agent.sock`** next to the api's socket, in the same 0700 folder. The main
  process passes listed routes on with the token added, as it does for the phone
  (`src/phone/server.js`). Not on the list: deleting books, a book's text, the
  library folder, backups, turning voice models on or off, stopping the app.
- **Settings are listed too**, by name. Those that move, rename or delete files
  are refused, not silently dropped.
- **The command** is one Python file without dependencies, run with the app's
  own Python. It never guesses between two books, prints what it replaced, and
  answers in JSON with `--json`.
- **Looking always, changing on request.** Every GET on the list works. The rest
  needs `{"write": true}` in `~/.config/Kotoba/agent.json`, read on every request;
  a refusal names the file, and the skill has the agent ask the user before
  writing it. Not in `settings.json`: a slip there would cost the app its
  other settings. Nothing about it in the app's Settings: it would worry people
  who never use an agent, and suggest a lock that it isn't.
- **Installed at every start**: `~/.local/bin/kotoba`, and links in
  `~/.claude/skills` and `~/.agents/skills` where those agents are in use. What
  the user deletes stays away, and files there that aren't ours stay. With
  another `kotoba` on PATH (the AUR has one, ADR 27) ours isn't put in front of
  it: the skill names `~/.local/share/kotoba/agent/kotoba`, which always works.
  Not published separately: the skill has to fit the version of the command.
- **An open window follows.** Changes made with the command carry
  `X-Kotoba-Client: cli`; for a book the api then publishes
  `settings.changed`, which makes the window fetch its books again, once for a
  burst of changes.

## Consequences

- The write value is a moment to ask, against an agent that means well but is
  mistaken. It is no wall: a coding agent runs as the user, and can edit
  `agent.json` or the library's database itself. What limits it is its own
  permissions.
- Uninstalling the package leaves the command and the links in the home folder.
- Titles, authors and settings go to whoever runs the agent when it
  looks them up. The user guide says so.
- Titles come from book files, so an agent reads text by strangers. The skill
  tells it to treat them as data, and the list keeps the damage small.
- Kotoba has to be open. Settings in a file that also works while it is closed
  can come later, behind the same `kotoba config` commands.
- Not on Windows, where the api has no sockets (ADR 37).

## Source

`apps/desktop/src/agent/`, `apps/desktop/agent/`
