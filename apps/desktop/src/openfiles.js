// "Open with > Kotoba" from a file manager (#93): files named on the command
// line, at the first start or handed over by a second one (main.js's
// `second-instance`), are sent to the api, and the first one opens. A single
// file only opens, unless the user wants opened files added (a setting the
// api looks at); several at once are added, since only one can be shown.
//
// Nothing happens until ready() says the api answers and the page is loaded;
// until then (a normal start, or all of first-run setup) files just wait.
//
// No electron import, so it runs under plain `node --test`.
"use strict";

const crypto = require("node:crypto");
const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");
const { pipeline } = require("node:stream/promises");
const { fileURLToPath } = require("node:url");

const { connectOpts } = require("./endpoint");
const { UPSTREAM_HOST } = require("./scheme");

// Keep in step with electron-builder.yml's mimeTypes, build/installer.nsh and
// packaging/aur/kotoba-audiobooks.desktop.
const EXTENSIONS = new Set([".pdf", ".epub", ".mobi", ".docx", ".txt", ".md", ".markdown"]);
const SUPPORTED_TEXT = "Kotoba opens PDF, EPUB, MOBI, Word (.docx), text and Markdown files.";

const READ_ERRORS = {
  ENOENT: "The file isn't there any more.",
  EACCES: "Kotoba isn't allowed to read this file.",
  EPERM: "Kotoba isn't allowed to read this file.",
  EBUSY: "Another program is using this file.",
};

// Windows starts Kotoba once per selected file. Files that arrive this soon
// after each other belong to one selection: all are imported, one opens.
const SAME_SELECTION_MS = 2000;

// The arguments meant for the app: everything after the program, or in a dev
// run (`electron [switches] <app dir> ...`) after the app's folder.
function appArgs(argv, { appPath = null, cwd = process.cwd() } = {}) {
  if (!appPath) return argv.slice(1);
  const at = argv.findIndex((a, i) => i > 0 && path.resolve(cwd, a) === path.resolve(appPath));
  return at === -1 ? [] : argv.slice(at + 1);
}

// Absolute paths of the files in `argv` (without the program itself), read
// relative to `cwd`. Switches are skipped, and so are folders (Kotoba isn't
// offered for them).
function filesFromArgs(args, cwd) {
  const files = [];
  for (const arg of args) {
    if (!arg || arg.startsWith("-")) continue;
    let file = arg;
    if (/^file:/i.test(arg)) {
      try {
        file = fileURLToPath(arg);
      } catch {
        // not a local file: reported by name below
      }
    }
    const full = path.resolve(cwd, file);
    if (fs.statSync(full, { throwIfNoEntry: false })?.isDirectory()) continue;
    if (!files.includes(full)) files.push(full);
  }
  return files;
}

// `args` without the files, for relaunching the app: what was opened once
// shouldn't open again.
function argsWithoutFiles(args, cwd) {
  return args.filter((a) => filesFromArgs([a], cwd).length === 0);
}

// Streams one file to POST /api/docs?reuse=true (an identical book that's
// already there is returned instead of copied). `single`: the only file that
// was opened. Resolves to the document, or rejects with a message to show.
async function uploadFile({ endpoint, token, file, single = false, httpRequest = http.request }) {
  // Opened before anything is sent, so an unreadable file gets its own message.
  const handle = await fs.promises.open(file).catch((err) => {
    // Node reads arguments as UTF-8 and puts this character for what isn't (a
    // name from an old ZIP file, say): the file is there, under another name.
    if (err.code === "ENOENT" && file.includes("\ufffd")) {
      throw new Error("Kotoba can't read the name of this file or of its folder. Rename it, then open it again.");
    }
    throw new Error(READ_ERRORS[err.code] || `The file can't be read (${err.code}).`);
  });
  try {
    return await sendFile(handle, { endpoint, token, file, single, httpRequest });
  } finally {
    await handle.close().catch(() => {});
  }
}

async function sendFile(handle, { endpoint, token, file, single, httpRequest }) {
  const { size } = await handle.stat();
  const boundary = `kotoba-${crypto.randomBytes(16).toString("hex")}`;
  // Escaped the way browsers do it.
  const name = path.basename(file).replace(/"/g, "%22").replace(/\r/g, "%0D").replace(/\n/g, "%0A");
  const head = Buffer.from(
    `--${boundary}\r\nContent-Disposition: form-data; name="file"; filename="${name}"\r\nContent-Type: application/octet-stream\r\n\r\n`,
  );
  const tail = Buffer.from(`\r\n--${boundary}--\r\n`);
  const headers = {
    host: UPSTREAM_HOST,
    "content-type": `multipart/form-data; boundary=${boundary}`,
    "content-length": head.length + size + tail.length,
  };
  if (token) headers.authorization = `Bearer ${token}`;

  const req = httpRequest({ ...connectOpts(endpoint), method: "POST", path: `/api/docs?reuse=true&library=true${single ? "&opened=true" : ""}`, headers });
  const answered = new Promise((resolve, reject) => {
    req.on("error", reject);
    req.on("close", () => reject(new Error("Kotoba stopped before the import was done")));
    req.on("response", (res) => {
      let body = "";
      res.setEncoding("utf8");
      res.on("data", (c) => (body += c));
      res.on("error", reject);
      // (After an answer the "close" above changes nothing.)
      res.on("end", () => {
        let json = null;
        try {
          json = JSON.parse(body);
        } catch {
          // not JSON: the status is all there is
        }
        if (res.statusCode < 300 && json && json.id) resolve(json);
        else reject(new Error(json && typeof json.detail === "string" ? json.detail : `the import failed (HTTP ${res.statusCode})`));
      });
    });
  });
  const sent = pipeline(async function* () {
    yield head;
    yield* handle.createReadStream({ autoClose: false });
    yield tail;
  }, req);
  // The api may refuse a file (too large, say) before all of it was sent:
  // then its answer counts, not the broken pipe. Any other failure ends the
  // request, which rejects below.
  sent.catch(() => {});
  return answered;
}

// `upload(file, single)` -> document; `openDoc(id)` shows a book; `changed()` tells
// the window the library has new books; `report(problems)` shows messages,
// [{ file, message }].
function createOpenFiles({ upload, openDoc, changed, report, now = Date.now }) {
  const waiting = []; // { file, opens }
  let isReady = false;
  let lastAdded = -Infinity;
  let selection = null; // { opened, files: Set }: shared by the files of one selection
  let working = null;

  async function work() {
    while (isReady && waiting.length) {
      const problems = [];
      while (isReady && waiting.length) {
        const { file, selection: group } = waiting.shift();
        if (!EXTENSIONS.has(path.extname(file).toLowerCase())) {
          problems.push({ file, message: SUPPORTED_TEXT });
          continue;
        }
        try {
          const doc = await upload(file, group.files.size === 1);
          changed();
          if (!group.opened) {
            group.opened = true;
            openDoc(doc.id);
          }
        } catch (err) {
          problems.push({ file, message: err && err.message ? err.message : String(err) });
        }
      }
      if (problems.length) report(problems);
    }
  }

  function run() {
    if (!working) {
      working = work().finally(() => {
        working = null;
      });
    }
    return working;
  }

  return {
    // Resolves once everything that can be handled now has been.
    add(files) {
      if (!files.length) return Promise.resolve();
      // While Kotoba is still starting everything counts as one selection: a
      // slow start can spread Explorer's launches out further than that.
      if (!selection || (isReady && now() - lastAdded > SAME_SELECTION_MS)) selection = { opened: false, files: new Set() };
      lastAdded = now();
      for (const file of files) {
        // The same file again is an impatient second double-click, not a
        // selection of several.
        if (selection.files.has(file)) continue;
        selection.files.add(file);
        waiting.push({ file, selection });
      }
      return run();
    },
    ready() {
      isReady = true;
      return run();
    },
    // The api is going away (a crash, a retry): later files wait again.
    notReady() {
      // They don't belong to what was opened before it went.
      if (isReady) selection = null;
      isReady = false;
    },
  };
}

// One message box for all problems of a round.
function problemMessage(problems) {
  const name = (p) => path.basename(p.file);
  if (problems.length === 1) return { message: `Kotoba can't open ${name(problems[0])}`, detail: problems[0].message };
  return {
    message: `Kotoba can't open ${problems.length} files`,
    detail: problems.map((p) => `${name(p)}: ${p.message}`).join("\n"),
  };
}

module.exports = { appArgs, filesFromArgs, argsWithoutFiles, uploadFile, createOpenFiles, problemMessage, EXTENSIONS };
