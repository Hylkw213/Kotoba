"use strict";
// The `kotoba` command end to end: the installed wrapper and script, over
// agent.sock, to a fake api on a socket of its own (src/agent, ADR 55).
const test = require("node:test");
const assert = require("node:assert/strict");
const { execFile } = require("node:child_process");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");

const { createAgentAccess } = require("../src/agent");
const { isAllowed, SETTINGS } = require("../src/agent/server");
const { requestOverSocket } = require("../src/scheme");

const SOURCE = path.join(__dirname, "..", "agent");
const skip = process.platform === "win32" ? "no unix sockets" : false;

const book = (id, title, more = {}) => ({ id, title, author: null, series: null, language: "en", finished: false, speed: 1, collection_ids: [], ...more });

async function setup(t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-agent-"));
  const homeDir = path.join(dir, "home");
  const base = path.join(dir, "base");
  const apiSock = path.join(dir, "api.sock");
  const socket = path.join(dir, "agent.sock");
  const books = [book("aaaaaa01", "Kokoro"), book("aaaaaa02", "Botchan"), book("aaaaaa03", "Botchan in English")];
  const cols = [{ id: "c1", name: "Japanese", book_count: 1, document_ids: ["aaaaaa02"] }];
  const settings = { default_speed: 1, default_engine_id: "kokoro", default_voice_id: "af_heart" };
  const generation = { downloads_paused: false, paused: false, vram_pressure: false, disk_full: null, items: [{ doc_id: "aaaaaa01", title: "Kokoro", state: "queued", fraction: 0 }] };
  const seen = [];
  const refuse = new Set(); // urls answered with an error
  const env0 = { path: "/usr/bin", diskFull: false };
  const api = http.createServer(async (req, res) => {
    let text = "";
    for await (const c of req) text += c;
    const body = text ? JSON.parse(text) : undefined;
    seen.push({ method: req.method, url: req.url, headers: req.headers, body });
    const send = (value, status = 200) => {
      res.writeHead(status, { "content-type": "application/json" });
      res.end(status === 204 ? undefined : JSON.stringify(value));
    };
    if (refuse.has(req.url)) return send({ detail: "refused" }, 422);
    const [, , what, id, , item] = req.url.split("/");
    if (what === "docs" && req.method === "GET") return send(books);
    if (what === "docs") return send(Object.assign(books.find((b) => b.id === id), body));
    if (what === "engines") return send([{ id: "kokoro", voices: [{ id: "af_sky", name: "Sky", language: "en-US" }, { id: "jf_alpha", name: "Alpha", language: "ja" }] }]);
    if (what === "generation") return send(generation);
    if (what === "settings") {
      if (body?.default_speed > 3.5) return send({ detail: [{ loc: ["body", "default_speed"], msg: "too fast" }] }, 422);
      return send(Object.assign(settings, body));
    }
    if (what === "collections" && !id && req.method === "GET") return send(cols);
    if (what === "collections" && !id) {
      if (cols.some((c) => c.name.toLowerCase() === body.name.toLowerCase())) return send({ detail: "taken" }, 409);
      cols.push({ id: "c2", name: body.name, book_count: 0, document_ids: [] });
      return send(cols.at(-1), 201);
    }
    const col = cols.find((c) => c.id === id);
    if (item) col.document_ids.push(item);
    else if (req.method === "DELETE") return cols.splice(cols.indexOf(col), 1), send(null, 204);
    col.book_count = col.document_ids.length;
    send(col);
  });
  await new Promise((r) => api.listen(apiSock, () => r(undefined)));

  let saved = {};
  const logged = [];
  const writeFile = path.join(dir, "agent.json");
  const allow = (text = '{"write": true}') => fs.writeFileSync(writeFile, text);
  const again = () => createAgentAccess({
    readSettings: () => saved,
    writeSettings: (patch) => {
      if (env0.diskFull) throw new Error("ENOSPC");
      saved = JSON.parse(JSON.stringify({ ...saved, ...patch }));
    },
    writeFile,
    log: (m) => logged.push(m),
    apiSocket: () => apiSock,
    token: "launch-token",
    homeDir,
    envPath: env0.path,
  });
  const access = again();
  const where = { base, sourceDir: SOURCE, python: path.join(dir, "no-python-here"), socket };
  t.after(async () => {
    await access.stop();
    api.closeAllConnections();
    await new Promise((r) => api.close(r));
    fs.rmSync(dir, { recursive: true, force: true });
  });
  const command = path.join(homeDir, ".local", "bin", "kotoba");
  const env = { ...process.env };
  delete env.KOTOBA_SOCKET;
  delete env.KOTOBA_URL;
  /** @returns {Promise<{ code: number, out: string, err: string }>} */
  const kotoba = (...args) =>
    new Promise((resolve) => execFile(path.join(base, "agent", "kotoba"), args, { env }, (e, out, err) => resolve({ code: e ? Number(e.code) : 0, out, err })));
  return { generation, access, again, allow, writeFile, logged, refuse, env: env0, where, homeDir, base, socket, books, cols, settings, seen, kotoba, command, saved: () => saved };
}

const linkOf = (s, agent) => path.join(s.homeDir, agent, "skills", "kotoba");

const there = (p) => fs.lstatSync(p, { throwIfNoEntry: false }) !== undefined;

test("a start installs the command and the skill; looking works, changing doesn't", { skip }, async (t) => {
  const s = await setup(t);
  fs.mkdirSync(path.join(s.homeDir, ".claude"), { recursive: true });
  await s.access.start(s.where);
  assert.equal(fs.statSync(s.socket).mode & 0o777, 0o600);
  assert.match(fs.readFileSync(path.join(linkOf(s, ".claude"), "SKILL.md"), "utf8"), /^---\nname: kotoba\n/);
  assert.equal(there(path.join(s.homeDir, ".agents")), false); // no other agents here
  assert.equal(fs.readFileSync(s.command, "utf8"), fs.readFileSync(path.join(s.base, "agent", "kotoba"), "utf8"));
  assert.deepEqual(s.logged, []);

  assert.equal((await s.kotoba("books", "list")).code, 0);
  assert.equal((await s.kotoba("config", "get", "speed")).out, "1\n");
  assert.deepEqual(JSON.parse((await s.kotoba("status", "--json")).out), { running: true, write: false, file: s.writeFile });
  for (const args of [
    ["config", "set", "speed", "1.2"],
    ["books", "edit", "Kokoro", "--author", "x"],
    ["collections", "create", "New"],
    ["collections", "delete", "Japanese", "--yes"],
    ["queue", "add", "Kokoro"],
  ]) {
    const r = await s.kotoba(...args);
    assert.equal(r.code, 4, args.join(" "));
    assert.ok(r.err.includes(`put {"write": true} in ${s.writeFile}`), r.err);
  }
  assert.deepEqual(s.seen.filter((r) => r.method !== "GET"), []);
});

test("the write value counts at once, and only as exactly true", { skip }, async (t) => {
  const s = await setup(t);
  await s.access.start(s.where);
  const set = async () => (await s.kotoba("config", "set", "speed", "1.2")).code;
  s.allow();
  assert.equal(await set(), 0);
  assert.match((await s.kotoba("status")).out, /change them/);
  for (const bad of ['{"write": false}', '{"write": "true"}', '{"write": 1}', '{"write": tru', "true", "null", "[]", ""]) {
    s.allow(bad);
    assert.equal(await set(), 4, bad);
  }
  s.allow();
  assert.equal(await set(), 0);
  fs.rmSync(s.writeFile);
  assert.equal(await set(), 4);
});

test("what the user deleted stays away", { skip }, async (t) => {
  const s = await setup(t);
  fs.mkdirSync(path.join(s.homeDir, ".claude"), { recursive: true });
  await s.access.start(s.where);
  const link = linkOf(s, ".claude");
  fs.unlinkSync(link);
  fs.rmSync(s.command);
  fs.mkdirSync(path.join(s.homeDir, ".agents")); // a new agent does get it
  await s.access.start(s.where);
  assert.deepEqual([there(s.command), there(link), there(linkOf(s, ".agents"))], [false, false, true]);
});

test("without coding agents a start adds nothing to the home folder", { skip }, async (t) => {
  const s = await setup(t);
  await s.access.start(s.where);
  assert.equal(fs.existsSync(s.homeDir), false);
});

test("somebody else's kotoba and skill are left alone", { skip }, async (t) => {
  const s = await setup(t);
  const skill = linkOf(s, ".claude");
  fs.mkdirSync(skill, { recursive: true });
  fs.mkdirSync(path.dirname(s.command), { recursive: true });
  fs.writeFileSync(s.command, "a dictionary");
  await s.access.start(s.where);
  assert.deepEqual(s.logged, [s.command, skill].map((p) => `kotoba command: Something else is already at ${p}.`));
  assert.equal(fs.readFileSync(s.command, "utf8"), "a dictionary");
  assert.ok(fs.statSync(skill).isDirectory());
});

test("the command finds books by name, and never guesses", { skip }, async (t) => {
  const s = await setup(t);
  await s.access.start(s.where);
  s.allow();
  const list = await s.kotoba("books", "list", "--json", "--collection", "japanese");
  assert.equal(list.err, "");
  assert.deepEqual(JSON.parse(list.out), []); // by the books' own collection_ids

  const edit = await s.kotoba("books", "edit", "kokoro", "--author", "Natsume Sōseki", "--speed", "1.2", "--finished", "on");
  assert.equal(edit.err, "");
  assert.match(edit.out, /author - -> Natsume Sōseki/);
  assert.equal(s.books[0].author, "Natsume Sōseki");
  assert.equal(s.books[0].speed, 1.2);
  assert.equal(s.books[0].finished, true);
  const patch = s.seen.find((r) => r.method === "PATCH");
  assert.equal(patch.headers.authorization, "Bearer launch-token");
  assert.equal(patch.headers["x-kotoba-client"], "cli");

  // A whole title wins from being part of another; a part of two is refused.
  assert.equal((await s.kotoba("books", "show", "Botchan")).code, 0);
  const several = await s.kotoba("books", "edit", "Botch", "--author", "x");
  assert.equal(several.code, 1);
  assert.match(several.err, /matches 2 books[\s\S]*aaaaaa02 {2}Botchan/);
  assert.equal(s.books[1].author, null);
});

test("collections: make, fill, and delete only an empty one or with --yes", { skip }, async (t) => {
  const s = await setup(t);
  await s.access.start(s.where);
  s.allow();
  const none = await s.kotoba("collections", "create", "New", "no such book");
  assert.equal(none.code, 1);
  assert.equal(s.cols.length, 1); // nothing half made
  assert.match((await s.kotoba("collection", "create", "Novels", "Kokoro", "aaaaaa02")).out, /Made “Novels” with 2 book/);
  assert.equal((await s.kotoba("collections", "create", "novels")).code, 1);

  const refused = await s.kotoba("collections", "delete", "Novels");
  assert.equal(refused.code, 1);
  assert.match(refused.err, /--yes/);
  assert.equal((await s.kotoba("collections", "delete", "Novels", "--yes")).code, 0);
  assert.deepEqual(s.cols.map((c) => c.name), ["Japanese"]);
});

test("a book that was only opened is not one of the library", { skip }, async (t) => {
  const s = await setup(t);
  await s.access.start(s.where);
  s.allow();
  s.books.push(book("aaaaaa04", "Short", { ephemeral: true }));
  assert.deepEqual(JSON.parse((await s.kotoba("books", "list", "--json")).out).map((b) => b.title), ["Kokoro", "Botchan", "Botchan in English"]);
  assert.equal(JSON.parse((await s.kotoba("books", "show", "Short", "--json")).out)[0].in_library, false);
  const create = await s.kotoba("collections", "create", "Mine", "Short", "Kokoro");
  assert.equal(create.code, 1);
  assert.match(create.err, /not in the library, only opened: “Short”/);
  assert.equal((await s.kotoba("collections", "add", "Japanese", "Short")).code, 1);
  assert.deepEqual(s.cols.map((c) => c.document_ids), [["aaaaaa02"]]); // nothing half made
});

test("settings: set one, and hear why a value is refused", { skip }, async (t) => {
  const s = await setup(t);
  await s.access.start(s.where);
  s.allow();
  assert.match((await s.kotoba("config", "set", "speed", "1.2")).out, /speed 1 -> 1.2/);
  assert.equal(s.settings.default_speed, 1.2);
  const fast = await s.kotoba("config", "set", "speed", "9");
  assert.deepEqual([fast.code, fast.err], [1, "kotoba: default_speed: too fast\n"]);
  assert.equal((await s.kotoba("config", "set", "library_folder_path", "/")).code, 2);
  assert.equal((await s.kotoba("config", "set", "auto-rewind", "maybe")).code, 2);

  const fields = [...fs.readFileSync(path.join(SOURCE, "kotoba.py"), "utf8").matchAll(/^ {4}"[a-z-]+": \("([a-z_]+)", "/gm)].map((m) => m[1]);
  assert.ok(fields.length > 15);
  assert.deepEqual(fields.filter((f) => !SETTINGS.has(f)), []);
});

test("the socket itself refuses what the command doesn't offer", { skip }, async (t) => {
  const s = await setup(t);
  await s.access.start(s.where);
  s.allow();
  const ask = (method, p, json) => requestOverSocket(s.socket, { method, path: p, json });
  for (const [method, p] of [
    ["DELETE", "/api/docs/aaaaaa01"],
    ["GET", "/api/docs/aaaaaa01/text"],
    ["POST", "/api/backup/restore"],
    ["POST", "/api/shutdown"],
    ["DELETE", "/api/stats"],
    ["GET", "/api/docs/../backup/status"],
    ["GET", "/api/docs/%2e%2e/backup/status"],
  ]) {
    assert.equal((await ask(method, p)).status, 404, `${method} ${p}`);
  }
  assert.equal((await ask("PUT", "/api/settings", { library_folder_path: "/", default_speed: 1.5 })).status, 403);
  assert.equal((await ask("PUT", "/api/settings", { default_ephemeral: true })).status, 403);
  assert.equal((await ask("PATCH", "/api/docs/aaaaaa01/settings", { ephemeral: false })).status, 403);
  assert.equal((await ask("PUT", "/api/settings", [1])).status, 400);
  assert.equal((await ask("PUT", "/api/settings", { languages_read: ["x".repeat(300_000)] })).status, 400);
  assert.equal(s.settings.default_speed, 1);
  assert.equal(s.seen.length, 0);
  assert.equal(isAllowed("GET", "/api/docs/"), false);
});

test("says so when Kotoba is closed", { skip }, async (t) => {
  const s = await setup(t);
  await s.access.start(s.where);
  s.allow();
  await s.access.stop();
  const closed = await s.kotoba("books", "list");
  assert.equal(closed.code, 3);
  assert.match(closed.err, /Open the Kotoba app/);
});

// Found by trying to break it.

test("what was changed before a refusal is told, in both formats", { skip }, async (t) => {
  const s = await setup(t);
  await s.access.start(s.where);
  s.allow();
  s.refuse.add("/api/docs/aaaaaa01/settings");
  const plain = await s.kotoba("books", "edit", "Kokoro", "--author", "A", "--speed", "2");
  assert.equal(plain.code, 1);
  assert.match(plain.out, /author - -> A/);
  const json = await s.kotoba("books", "edit", "Kokoro", "--author", "B", "--speed", "2", "--json");
  assert.deepEqual(JSON.parse(json.out)[0].changed, { author: ["A", "B"] });
  s.refuse.add("/api/docs/aaaaaa02/details");
  assert.match((await s.kotoba("books", "edit", "aaaaaa03", "aaaaaa02", "--author", "C")).err, /1 of 2 books were done before it/);
});

test("odd names and numbers", { skip }, async (t) => {
  const s = await setup(t);
  await s.access.start(s.where);
  s.allow();
  s.books.push(book("bbbbbb01", "Cafe\u0301"), book("bbbbbb02", "\x1b[2Jred one"), book("bbbbbb03", "red\ntwo"));
  assert.equal((await s.kotoba("books", "show", "caf\u00e9")).code, 0);
  const several = await s.kotoba("books", "show", "red");
  assert.ok(!several.err.includes("\x1b") && several.err.trim().split("\n").length === 3, several.err);
  for (const n of ["nan", "inf", "1e999"]) assert.equal((await s.kotoba("books", "edit", "Kokoro", "--speed", n)).code, 2);
  // A part of a name is enough to add to a collection, not to delete one.
  assert.equal((await s.kotoba("collections", "delete", "Japan", "--yes")).code, 1);
  assert.equal(s.cols.length, 1);
});

test("one place that can't be written doesn't stop the rest", { skip }, async (t) => {
  const s = await setup(t);
  fs.mkdirSync(path.join(s.homeDir, ".claude"), { recursive: true });
  fs.writeFileSync(path.join(s.homeDir, ".claude", "skills"), "a file");
  await s.access.start(s.where);
  assert.match(s.logged.join(), /skills.kotoba couldn't be made/);
  assert.equal((await s.kotoba("status")).code, 0);
});

test("another kotoba on PATH isn't hidden; the skill names the full path", { skip }, async (t) => {
  const s = await setup(t);
  const bin = path.join(s.homeDir, "usr-bin");
  fs.mkdirSync(bin, { recursive: true });
  fs.mkdirSync(path.join(s.homeDir, ".claude"));
  fs.writeFileSync(path.join(bin, "kotoba"), "a dictionary");
  s.env.path = `${path.dirname(s.command)}:${bin}`;
  const access = s.again();
  t.after(() => access.stop());
  await access.start(s.where);
  const own = path.join(s.base, "agent", "kotoba");
  assert.equal(fs.existsSync(s.command), false);
  assert.ok(fs.existsSync(own));
  assert.ok(fs.readFileSync(path.join(linkOf(s, ".claude"), "SKILL.md"), "utf8").includes(`use \`${own}\` instead`));
});

test("a full disk doesn't stop it, and a restart brings a lost socket back", { skip }, async (t) => {
  const s = await setup(t);
  fs.mkdirSync(path.join(s.homeDir, ".claude"), { recursive: true });
  s.env.diskFull = true;
  await s.access.start(s.where);
  assert.match(s.logged.join(), /ENOSPC/);
  fs.unlinkSync(s.socket);
  await s.access.start(s.where);
  assert.equal((await s.kotoba("books", "list")).code, 0);
});

test("the queue says why it waits, and a voice in another language is told", { skip }, async (t) => {
  const s = await setup(t);
  await s.access.start(s.where);
  s.allow();
  assert.doesNotMatch((await s.kotoba("queue", "list")).out, /Nothing is being prepared/);
  // A full card doesn't hold a voice on the CPU, and a card without room for the voice holds the queue too.
  s.generation.vram_pressure = true;
  assert.equal(JSON.parse((await s.kotoba("queue", "list", "--json")).out).waiting, null);
  Object.assign(s.generation, { vram_pressure: false, paused: true });
  const states = s.generation.items.map((i) => i.state);
  for (const i of s.generation.items) i.state = "queued";
  assert.match((await s.kotoba("queue", "list")).out, /Nothing is being prepared now. Too little video memory/);
  // The book that is listened to goes on on the CPU.
  s.generation.items[0].state = "generating";
  const some = (await s.kotoba("queue", "list")).out;
  assert.doesNotMatch(some, /Nothing is being prepared/);
  assert.match(some, /Only the book that is listened to is being prepared now. Too little video memory/);
  s.generation.items.forEach((i, n) => (i.state = states[n]));
  s.generation.disk_full = { kind: "full", message: "The disk is full." };
  assert.equal(JSON.parse((await s.kotoba("queue", "list", "--json")).out).waiting, "The disk is full.");

  Object.assign(s.books[0], { title: "坊っちゃん", language: "ja" });
  const wrong = await s.kotoba("books", "edit", "aaaaaa01", "--voice", "kokoro/af_sky", "--json");
  assert.equal(wrong.code, 0);
  assert.match(wrong.err, /af_sky speaks en-US, but “坊っちゃん” is in ja/);
  assert.equal(JSON.parse(wrong.out).length, 1);
  assert.equal((await s.kotoba("books", "edit", "aaaaaa01", "--voice", "kokoro/jf_alpha")).err, "");
  // Two columns for each Japanese character.
  const [head, first] = (await s.kotoba("books", "list")).out.split("\n");
  assert.equal(first.indexOf("  -"), head.indexOf("  AUTHOR") - "坊っちゃん".length);
});
