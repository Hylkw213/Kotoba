// Puts the `kotoba` command and the skill that explains it where terminals and
// coding agents look (ADR 55):
//
//   <base>/agent/                   copies of agent/ (the app's own files can
//                                   be inside an AppImage, gone when it closes)
//                                   and a `kotoba` that runs the copy with the
//                                   app's Python
//   ~/.local/bin/kotoba             the same `kotoba`, unless PATH already has
//                                   another program of that name
//   ~/.claude/skills/kotoba         -> <base>/agent/skill, if there is a ~/.claude
//   ~/.agents/skills/kotoba         the same, if there is a ~/.agents
//
// Done again at every start, so an update of the app updates them. Anything
// in those places that isn't ours is left alone: the AUR has another program
// called kotoba. What the user deleted isn't put back at a start. None of it
// allows changing anything: that is agent.json (./index.js). No `electron` import.
"use strict";

const fs = require("node:fs");
const path = require("node:path");

const MARKER = "# Written by the Kotoba app; it is updated at every start.";
const quote = (s) => `'${s.replaceAll("'", `'\\''`)}'`;

function wrapper({ python, script, socket }) {
  return `#!/bin/sh
${MARKER}
# Delete this file if you don't want it: it isn't put back at a start.
[ -n "$KOTOBA_SOCKET" ] || KOTOBA_SOCKET=${quote(socket)}
export KOTOBA_SOCKET
python=${quote(python)}
[ -x "$python" ] || python=python3
exec "$python" -I ${quote(script)} "$@"
`;
}

function places({ homeDir, base }) {
  const dir = path.join(base, "agent");
  return {
    dir,
    own: path.join(dir, "kotoba"),
    script: path.join(dir, "kotoba.py"),
    skill: path.join(dir, "skill"),
    command: path.join(homeDir, ".local", "bin", "kotoba"),
    links: [path.join(homeDir, ".claude", "skills", "kotoba"), path.join(homeDir, ".agents", "skills", "kotoba")],
  };
}

function exists(p) {
  try {
    return fs.lstatSync(p, { throwIfNoEntry: false }) !== undefined;
  } catch {
    return false; // a file where a folder should be: making it says so
  }
}

function commandIsOurs(file) {
  try {
    return fs.readFileSync(file, "utf8").includes(MARKER);
  } catch {
    return false;
  }
}

function linkIsOurs(link, target) {
  try {
    return fs.readlinkSync(link) === target;
  } catch {
    return false;
  }
}

// Another program called kotoba that a terminal finds by that name.
function otherOnPath(command, envPath = "") {
  const dirs = envPath.split(path.delimiter).filter((d) => path.isAbsolute(d) && d !== path.dirname(command));
  return dirs.map((d) => path.join(d, "kotoba")).find((f) => fs.existsSync(f) && !commandIsOurs(f)) ?? null;
}

/**
 * `placed`: what an earlier start put in place; if that is gone the user
 * deleted it, so it stays away.
 *
 * Returns what is in place now, and a sentence for each
 * thing that isn't: one place that can't be written never stops the others.
 * @param {{ homeDir: string, base: string, sourceDir: string, python: string, socket: string, placed: string[], envPath?: string }} where
 * @returns {{ placed: string[], problems: string[] }}
 */
function install({ homeDir, base, sourceDir, python, socket, placed, envPath }) {
  const at = places({ homeDir, base });
  const result = { placed: [], problems: [] };
  // Written, not copied: a copy would keep a package's read-only mode. And
  // renamed into place: a `kotoba` running now keeps reading the old one.
  const write = (file, text, mode = 0o644) => {
    fs.mkdirSync(path.dirname(file), { recursive: true });
    const tmp = `${file}.kotoba-tmp`;
    try {
      fs.writeFileSync(tmp, text, { mode });
      fs.renameSync(tmp, file);
    } catch (err) {
      fs.rmSync(tmp, { force: true });
      throw err;
    }
  };
  const put = (file, isOurs, wanted, create) => {
    try {
      if (exists(file)) {
        if (!isOurs(file)) return void result.problems.push(`Something else is already at ${file}.`);
      } else if (placed.includes(file) || !wanted) return;
      create();
      result.placed.push(file);
    } catch (err) {
      result.problems.push(`${file} couldn't be made (${err.code || err.message}).`);
    }
  };

  const command = wrapper({ python, script: at.script, socket });
  try {
    write(at.script, fs.readFileSync(path.join(sourceDir, "kotoba.py")));
    write(at.own, command, 0o755);
    // The skill names the one path that always is this command.
    const skill = fs.readFileSync(path.join(sourceDir, "skill", "SKILL.md"), "utf8");
    write(path.join(at.skill, "SKILL.md"), skill.replaceAll("{{command}}", () => at.own));
  } catch (err) {
    result.problems.push(`${at.dir} couldn't be written (${err.code || err.message}).`);
    return result;
  }

  const agentHome = (link) => path.dirname(path.dirname(link));
  const links = at.links.filter((link) => fs.existsSync(agentHome(link)));
  const other = otherOnPath(at.command, envPath);
  if (other && !exists(at.command)) result.problems.push(`${other} is another program called kotoba, so ours is only ${at.own}.`);
  else {
    put(at.command, commandIsOurs, links.length > 0 || fs.existsSync(path.dirname(at.command)), () => write(at.command, command, 0o755));
  }
  for (const link of links) {
    put(link, (file) => linkIsOurs(file, at.skill), true, () => {
      if (exists(link)) return;
      fs.mkdirSync(path.dirname(link), { recursive: true });
      fs.symlinkSync(at.skill, link);
    });
  }
  return result;
}

module.exports = { install };
