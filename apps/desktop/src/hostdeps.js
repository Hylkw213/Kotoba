// The programs Kotoba runs as subprocesses and doesn't ship itself:
// ffmpeg (api: audio encoding), espeak-ng (Kokoro: phonemes for words not
// in its dictionary), tesseract with English data (api: OCR of scanned
// PDFs). The deb/pacman/AUR packages depend on them; the AppImage and
// tar.gz can't declare dependencies, so the app checks at startup and
// refuses to start without them (ADR 0028) -- each one breaks a core path.
// On Windows (ADR 0037) the installer ships all three
// (scripts/fetch-windows-tools.sh -> resources/tools; bundledTools() below),
// and hostPath() puts them first. A build without them (dev mode) falls
// back to the user's own, installed with winget; two of those installers
// (eSpeak NG's, UB Mannheim's tesseract) don't add themselves to PATH, so
// hostPath() also adds their install dirs for the lookup and for the
// api/engine processes. Pure apart from the injected `which`/`run`/`exists`,
// so it's testable under plain `node --test`.
"use strict";

const fs = require("node:fs");
const path = require("node:path");

const PROGRAMS = ["ffmpeg", "espeak-ng", "tesseract"];

// Names of what's missing, in PROGRAMS order. "tesseract-eng" means
// tesseract is installed but without its English language data.
// `env`: extra variables for the tesseract check (bundledTools().env, so the
// bundled tesseract is asked about its own tessdata).
async function missing({ which, run, env }) {
  const out = [];
  for (const name of PROGRAMS) {
    if (!(await which(name))) out.push(name);
  }
  if (!out.includes("tesseract")) {
    // The path which() found, not the bare name: on Windows that may be in
    // an install dir only hostPath() knows about.
    const { code, out: langs } = await run(await which("tesseract"), ["--list-langs"], env ? { env } : undefined);
    if (code !== 0 || !/^eng$/m.test(langs)) out.push("tesseract-eng");
  }
  return out;
}

// /etc/os-release text -> { ID: "arch", ID_LIKE: "...", ... }.
function parseOsRelease(text) {
  const fields = {};
  for (const line of String(text || "").split("\n")) {
    const m = line.match(/^([A-Z_]+)=(.*)$/);
    if (m) fields[m[1]] = m[2].replace(/^"|"$/g, "");
  }
  return fields;
}

// Per-distro package names for each entry missing() can return.
const PACKAGES = {
  arch: { ffmpeg: "ffmpeg", "espeak-ng": "espeak-ng", tesseract: "tesseract", "tesseract-eng": "tesseract-data-eng" },
  debian: { ffmpeg: "ffmpeg", "espeak-ng": "espeak-ng", tesseract: "tesseract-ocr", "tesseract-eng": "tesseract-ocr-eng" },
  fedora: { ffmpeg: "ffmpeg-free", "espeak-ng": "espeak-ng", tesseract: "tesseract", "tesseract-eng": "tesseract-langpack-eng" },
};

// The command that installs exactly what's missing on this distro. A
// missing tesseract also needs its English data, which no distro installs
// with it by default. null on an unknown distro: missingReport() then says
// what to install in words.
function installCommand(names, osRelease = {}) {
  const want = names.includes("tesseract") && !names.includes("tesseract-eng") ? [...names, "tesseract-eng"] : names;
  const id = `${osRelease.ID || ""} ${osRelease.ID_LIKE || ""}`.toLowerCase();
  const pick = (distro) => want.map((n) => PACKAGES[distro][n]).join(" ");
  if (id.includes("arch")) return `sudo pacman -S --needed ${pick("arch")}`;
  if (id.includes("fedora") || id.includes("rhel")) return `sudo dnf install -y ${pick("fedora")}`;
  if (id.includes("debian") || id.includes("ubuntu")) return `sudo apt install -y ${pick("debian")}`;
  return null;
}

// Where the winget packages below put their programs, when that's not on
// PATH: per-machine and per-user install dirs, and winget's own links dir
// (on PATH for new sessions, but not for an app started before the install).
function windowsToolDirs(env) {
  const pf = [env.ProgramFiles, env["ProgramFiles(x86)"]].filter(Boolean);
  const local = env.LOCALAPPDATA;
  return [
    ...pf.map((d) => path.win32.join(d, "eSpeak NG")),
    ...pf.map((d) => path.win32.join(d, "Tesseract-OCR")),
    ...(local ? [path.win32.join(local, "Programs", "Tesseract-OCR"), path.win32.join(local, "Microsoft", "WinGet", "Links")] : []),
  ];
}

// The programs the Windows installer ships, in <resourcesDir>/tools
// (scripts/fetch-windows-tools.sh): `dirs` go first on PATH, `env` goes
// into the api/engine environment -- espeak-ng finds its data through
// ESPEAK_DATA_PATH (the folder holding espeak-ng-data; otherwise it asks the
// registry for an installed eSpeak NG), tesseract through TESSDATA_PREFIX
// (the tessdata folder itself). Setting both also keeps a user's own
// install of either from pointing ours at its (other version's) data.
// `vcRuntime`: Microsoft's C++ runtime DLLs, for the Python runtime
// (runtime.js, installVcRuntime), or null in a build without them.
// null off Windows and for a build without the tools (dev mode).
function bundledTools(resourcesDir, { platform = process.platform, exists = fs.existsSync } = {}) {
  if (platform !== "win32" || !resourcesDir) return null;
  const root = path.win32.join(resourcesDir, "tools");
  if (!exists(path.win32.join(root, "ffmpeg", "ffmpeg.exe"))) return null;
  const dir = (...p) => path.win32.join(root, ...p);
  return {
    dirs: [dir("ffmpeg"), dir("espeak-ng"), dir("tesseract")],
    env: { ESPEAK_DATA_PATH: dir("espeak-ng"), TESSDATA_PREFIX: dir("tesseract", "tessdata") },
    vcRuntime: exists(dir("vcruntime", "msvcp140.dll")) ? dir("vcruntime") : null,
  };
}

// PATH for the dependency check and the child processes: (Windows) the
// bundled tools' dirs first, so they win over anything the user has
// installed, then the app's own PATH, `registryPath` (see registryPath
// below) and the winget install dirs above. Unchanged elsewhere.
function hostPath(env, platform = process.platform, registryPath = "", bundledDirs = []) {
  const own = env.PATH || env.Path || "";
  if (platform !== "win32") return own;
  return [...bundledDirs, own, registryPath, ...windowsToolDirs(env)].filter(Boolean).join(";");
}

const REG_PATH_KEYS = ["HKLM\\SYSTEM\\CurrentControlSet\\Control\\Session Manager\\Environment", "HKCU\\Environment"];

// `reg query <key> /v Path` output -> the value, %VARS% expanded from `env`
// (Windows variable names are case-insensitive), or "".
function parseRegPath(text, env) {
  const m = /^\s*Path\s+REG_(?:EXPAND_)?SZ\s+(.*)$/im.exec(String(text || ""));
  if (!m) return "";
  const lookup = (name) => {
    const key = Object.keys(env).find((k) => k.toUpperCase() === name.toUpperCase());
    return key === undefined ? `%${name}%` : env[key];
  };
  return m[1].trim().replace(/%([^%]+)%/g, (_all, name) => lookup(name));
}

// Windows: PATH as the registry has it now, machine then user. winget adds
// a portable package's dir (ffmpeg) to the user PATH there, which an app
// started before the install doesn't see in its own environment -- this is
// what lets Retry find it without restarting Kotoba.
async function registryPath({ run, env }) {
  const parts = [];
  for (const key of REG_PATH_KEYS) {
    const { code, out } = await run("reg", ["query", key, "/v", "Path"]);
    if (code === 0) parts.push(parseRegPath(out, env));
  }
  return parts.filter(Boolean).join(";");
}

const WINGET_IDS = { ffmpeg: "Gyan.FFmpeg", "espeak-ng": "eSpeak-NG.eSpeak-NG", tesseract: "UB-Mannheim.TesseractOCR" };

// Windows: one winget command for every missing program (tesseract's
// installer includes the English data, so "tesseract-eng" alone means
// reinstall it). One command, several package ids (winget 1.6+), rather
// than commands joined with ";": that only works in PowerShell, and pasted
// into Command Prompt it stops at a winget usage error.
// --source winget: when the msstore source is broken (seen on a fresh
// Windows 11 24H2: a certificate error), winget otherwise refuses to pick a
// source and installs nothing. The agreement flags keep the pasted line from
// stopping at a Y/N prompt.
function windowsInstallCommand(names) {
  const ids = [...new Set(names.map((n) => WINGET_IDS[n === "tesseract-eng" ? "tesseract" : n]))];
  return `winget install -e --source winget --accept-package-agreements --accept-source-agreements ${ids.join(" ")}`;
}

// What each missing() entry is called on screen and what Kotoba does with it.
const ABOUT = {
  ffmpeg: { name: "ffmpeg", use: "Saves and converts the audio" },
  "espeak-ng": { name: "espeak-ng", use: "Works out how unusual words are pronounced" },
  tesseract: { name: "tesseract", use: "Reads the text in scanned PDFs" },
  "tesseract-eng": { name: "tesseract’s English data", use: "Lets tesseract read English text" },
};

// The "missing programs" screen: { text, detail, programs, command } for
// main.js's fail(). `detail` has to make sense without the `programs` list,
// which only splash.html shows (the setup popup doesn't).
function missingReport(names, { platform = process.platform, osRelease = {} } = {}) {
  const programs = names.map((n) => ABOUT[n]);
  const list = programs.map((p) => p.name);
  const listed = list.length > 1 ? `${list.slice(0, -1).join(", ")} and ${list.at(-1)}` : list[0];
  const command = platform === "win32" ? windowsInstallCommand(names) : installCommand(names, osRelease);
  const it = names.length > 1 ? "them" : "it";
  const use = names.length > 1 ? "" : `It ${programs[0].use[0].toLowerCase()}${programs[0].use.slice(1)}. `;
  const how = command ? `Install ${it} with the command below` : `Install ${it} with your distribution’s package manager`;
  // A distro's tesseract comes without the English data (see installCommand).
  const eng = !command && names.includes("tesseract") ? " (tesseract also needs its English language data)" : "";
  return {
    text: `Kotoba needs ${listed}`,
    detail: `${use}${how}${eng}, and Kotoba continues by itself.`,
    programs,
    command: command || undefined,
  };
}

module.exports = { PROGRAMS, missing, missingReport, parseOsRelease, installCommand, windowsInstallCommand, windowsToolDirs, bundledTools, hostPath, parseRegPath, registryPath };
