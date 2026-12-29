"use strict";

const fs = require("node:fs");
const path = require("node:path");

const NAME = "Kotoba Books";

// An ordinary folder in the home folder, for the books of someone who has no
// such folder yet. One that is there already is used; where the name is taken
// by something else (a file), it becomes "Kotoba Books 2".
function makeBooksFolder(homeDir) {
  for (let n = 1; ; n++) {
    const dir = path.join(homeDir, n === 1 ? NAME : `${NAME} ${n}`);
    try {
      fs.mkdirSync(dir);
      return dir;
    } catch (err) {
      if (err.code !== "EEXIST" || n === 100) throw err;
      try {
        fs.accessSync(dir, fs.constants.W_OK);
        if (fs.statSync(dir).isDirectory()) return dir;
      } catch {
        // a broken link, or somebody else's: the next name
      }
    }
  }
}

module.exports = { makeBooksFolder };
