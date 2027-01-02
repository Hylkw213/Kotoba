"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { appArgs, filesFromArgs, argsWithoutFiles, uploadFile, createOpenFiles, problemMessage, EXTENSIONS } = require("../src/openfiles");

function tmp(t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-openfiles-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  return dir;
}

test("appArgs: after the program, or after the app folder in a dev run", () => {
  assert.deepEqual(appArgs(["/opt/Kotoba/kotoba-audiobooks", "a.pdf"]), ["a.pdf"]);
  assert.deepEqual(appArgs(["electron", "--require", "/hook.js", ".", "a.pdf"], { appPath: "/repo/app", cwd: "/repo/app" }), ["a.pdf"]);
  assert.deepEqual(appArgs(["electron", "/hook.js"], { appPath: "/repo/app", cwd: "/" }), []);
});

test("filesFromArgs: spaces, non-ASCII, file:// URLs and relative paths", (t) => {
  const dir = tmp(t);
  const names = ["My Book.pdf", "本 の 虫.epub", "Café 100%.mobi"];
  const full = names.map((n) => path.join(dir, n));
  assert.deepEqual(filesFromArgs(names, dir), full);
  assert.deepEqual(filesFromArgs(full, "/"), full);
  assert.deepEqual(filesFromArgs(full.map((f) => pathToFileURL(f).href), "/"), full);
});

test("filesFromArgs: switches, folders and doubles are left out", (t) => {
  const dir = tmp(t);
  assert.deepEqual(filesFromArgs(["--no-sandbox", "-v", "", dir, ".", "a.pdf", "./a.pdf"], dir), [path.join(dir, "a.pdf")]);
  assert.deepEqual(argsWithoutFiles(["--no-sandbox", "a.pdf", "b.txt"], dir), ["--no-sandbox"]);
});

// What main.js would see, with uploads and the clock faked.
function setup({ fail = {} } = {}) {
  const s = { uploaded: [], single: [], opened: [], changed: 0, problems: [], time: 0 };
  const open = createOpenFiles({
    upload: async (file, single) => {
      if (fail[file]) throw new Error(fail[file]);
      if (single) s.single.push(file);
      s.uploaded.push(file);
      return { id: `doc:${file}` };
    },
    openDoc: (id) => s.opened.push(id),
    changed: () => s.changed++,
    report: (p) => s.problems.push(p),
    now: () => s.time,
  });
  return { s, open };
}

test("files wait until Kotoba is ready; all are imported and the first opens", async () => {
  const { s, open } = setup();
  await open.add(["/a.pdf", "/b.EPUB"]);
  s.time = 60_000; // Explorer's next launch, during a slow start
  await open.add(["/c.mobi"]);
  assert.deepEqual(s.uploaded, []);
  await open.ready();
  assert.deepEqual(s.uploaded, ["/a.pdf", "/b.EPUB", "/c.mobi"]);
  assert.deepEqual(s.opened, ["doc:/a.pdf"]);
  assert.deepEqual(s.single, []); // several: all are added
  assert.equal(s.changed, 3);
});

test("while running: one selection opens one book, a later file opens its own", async () => {
  const { s, open } = setup();
  await open.ready();
  await open.add(["/a.pdf"]);
  assert.deepEqual(s.single, ["/a.pdf"]);
  s.time = 500;
  await open.add(["/b.pdf"]);
  s.time = 10_000;
  await open.add(["/c.pdf"]);
  assert.deepEqual(s.opened, ["doc:/a.pdf", "doc:/c.pdf"]);
  assert.deepEqual(s.single, ["/a.pdf", "/c.pdf"]);
});

test("the same file opened twice is still one file: it only opens", async () => {
  const { s, open } = setup();
  await open.add(["/a.pdf"]); // while Kotoba starts
  await open.add(["/a.pdf"]);
  await open.ready();
  assert.deepEqual([s.uploaded, s.single, s.opened], [["/a.pdf"], ["/a.pdf"], ["doc:/a.pdf"]]);
  s.time = 10_000; // and while it is open
  const first = open.add(["/b.pdf"]);
  s.time = 10_800;
  await open.add(["/b.pdf"]);
  await first;
  assert.deepEqual([s.uploaded, s.single], [["/a.pdf", "/b.pdf"], ["/a.pdf", "/b.pdf"]]);
  s.time = 20_000; // later it opens again
  await open.add(["/a.pdf"]);
  assert.deepEqual(s.opened, ["doc:/a.pdf", "doc:/b.pdf", "doc:/a.pdf"]);
});

test("a book opened before a crash opens again during the restart", async () => {
  const { s, open } = setup();
  await open.ready();
  await open.add(["/a.pdf"]);
  s.time = 60_000;
  open.notReady();
  await open.add(["/a.pdf"]);
  await open.ready();
  assert.deepEqual(s.opened, ["doc:/a.pdf", "doc:/a.pdf"]);
  assert.deepEqual(s.single, ["/a.pdf", "/a.pdf"]);
});

test("after a crash files wait for the next start", async () => {
  const { s, open } = setup();
  await open.ready();
  open.notReady();
  await open.add(["/a.pdf"]);
  assert.deepEqual(s.uploaded, []);
  await open.ready();
  assert.deepEqual(s.opened, ["doc:/a.pdf"]);
});

test("problems are reported together; the first file that works opens", async () => {
  const { s, open } = setup({ fail: { "/bad.epub": "not a valid EPUB", "/gone.pdf": "The file isn't there any more." } });
  await open.ready();
  await open.add(["/notes.odt", "/gone.pdf", "/bad.epub", "/ok.pdf"]);
  assert.deepEqual(s.opened, ["doc:/ok.pdf"]);
  assert.equal(s.problems.length, 1);
  const { message, detail } = problemMessage(s.problems[0]);
  assert.equal(message, "Kotoba can't open 3 files");
  assert.match(detail, /notes\.odt: Kotoba opens PDF, EPUB, MOBI, Word \(\.docx\), text and Markdown files\.\ngone\.pdf: .*\nbad\.epub: not a valid EPUB/);
  assert.equal(problemMessage([s.problems[0][0]]).message, "Kotoba can't open notes.odt");
});

async function fakeApi(t, dir, answer) {
  const seen = {};
  const server = http.createServer((req, res) => {
    const parts = [];
    req.on("data", (c) => parts.push(c));
    req.on("end", () => {
      Object.assign(seen, { url: req.url, headers: req.headers, body: Buffer.concat(parts) });
      res.writeHead(answer.status, { "content-type": "application/json" });
      res.end(JSON.stringify(answer.json));
    });
  });
  const sock = process.platform === "win32" ? null : path.join(dir, "api.sock");
  await new Promise((r) => (sock ? server.listen(sock, r) : server.listen(0, "127.0.0.1", r)));
  t.after(() => server.close());
  return { seen, endpoint: sock || { host: "127.0.0.1", port: server.address().port } };
}

test("uploadFile streams the file with its name, the token and reuse", async (t) => {
  const dir = tmp(t);
  const file = path.join(dir, '本 "x".pdf');
  fs.writeFileSync(file, Buffer.alloc(300_000, "%PDF-"));
  const { seen, endpoint } = await fakeApi(t, dir, { status: 201, json: { id: "doc-1" } });
  assert.equal((await uploadFile({ endpoint, token: "T", file })).id, "doc-1");
  assert.equal(seen.url, "/api/docs?reuse=true&library=true");
  assert.equal(seen.headers.authorization, "Bearer T");
  assert.equal(Number(seen.headers["content-length"]), seen.body.length);
  assert.ok(seen.body.includes('filename="本 %22x%22.pdf"'));
  assert.ok(seen.body.includes(fs.readFileSync(file)));
  await uploadFile({ endpoint, token: "T", file, single: true });
  assert.equal(seen.url, "/api/docs?reuse=true&library=true&opened=true");
});

test("uploadFile rejects with the api's message, or the file's error", async (t) => {
  const dir = tmp(t);
  const file = path.join(dir, "a.epub");
  fs.writeFileSync(file, "x");
  const { endpoint } = await fakeApi(t, dir, { status: 400, json: { detail: "not a valid EPUB" } });
  await assert.rejects(uploadFile({ endpoint, token: null, file }), /^Error: not a valid EPUB$/);
  await assert.rejects(uploadFile({ endpoint, token: null, file: path.join(dir, "no.pdf") }), /isn't there any more/);
  // A name that isn't UTF-8 arrives like this.
  await assert.rejects(uploadFile({ endpoint, token: null, file: path.join(dir, "caf\ufffd.txt") }), /can't read the name .* Rename it/);
  if (process.getuid && process.getuid() !== 0) {
    fs.chmodSync(file, 0);
    await assert.rejects(uploadFile({ endpoint, token: null, file }), /isn't allowed to read/);
  }
});

test("the launcher entries and the Windows installer offer the same types", () => {
  const root = path.join(__dirname, "..");
  const types = ["application/pdf", "application/epub+zip", "application/x-mobipocket-ebook", "text/plain", "text/markdown", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"];
  const builder = fs.readFileSync(path.join(root, "electron-builder.yml"), "utf8");
  assert.deepEqual([.../^  mimeTypes:\n((?: {4}- .*\n)+)/m.exec(builder)[1].matchAll(/- (.*)/g)].map((m) => m[1]), types);
  const aur = fs.readFileSync(path.join(root, "..", "..", "packaging", "aur", "kotoba-audiobooks.desktop"), "utf8");
  assert.ok(aur.includes(`\nMimeType=${types.join(";")};\n`));
  const nsh = fs.readFileSync(path.join(root, "build", "installer.nsh"), "utf8");
  for (const [verb, n] of [["WriteRegStr", 1], ["DeleteRegValue", 1]]) {
    for (const ext of EXTENSIONS) {
      assert.equal(nsh.split(`${verb} SHELL_CONTEXT "Software\\Classes\\${ext}\\OpenWithProgids" "Kotoba.Book"`).length - 1, n, `${verb} ${ext}`);
    }
  }
});
