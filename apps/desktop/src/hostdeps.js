// The programs Kotoba runs as subprocesses and doesn't ship itself:
// ffmpeg (api: audio encoding), espeak-ng (Kokoro: phonemes for words not
// in its dictionary), tesseract with English data (api: OCR of scanned
// PDFs). The deb/pacman/AUR packages depend on them; the AppImage and
// tar.gz can't declare dependencies, so the app checks at startup and
// refuses to start without them (ADR 0028) -- each one breaks a core path.
// Pure apart from the injected `which`/`run`, so it's testable under
// plain `node --test`.
"use strict";

const PROGRAMS = ["ffmpeg", "espeak-ng", "tesseract"];

// Names of what's missing, in PROGRAMS order. "tesseract-eng" means
// tesseract is installed but without its English language data.
async function missing({ which, run }) {
  const out = [];
  for (const name of PROGRAMS) {
    if (!(await which(name))) out.push(name);
  }
  if (!out.includes("tesseract")) {
    const { code, out: langs } = await run("tesseract", ["--list-langs"]);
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
// with it by default. Unknown distros get the program names, never a dead
// end.
function installCommand(names, osRelease = {}) {
  const want = names.includes("tesseract") && !names.includes("tesseract-eng") ? [...names, "tesseract-eng"] : names;
  const id = `${osRelease.ID || ""} ${osRelease.ID_LIKE || ""}`.toLowerCase();
  const pick = (distro) => want.map((n) => PACKAGES[distro][n]).join(" ");
  if (id.includes("arch")) return `sudo pacman -S --needed ${pick("arch")}`;
  if (id.includes("fedora") || id.includes("rhel")) return `sudo dnf install -y ${pick("fedora")}`;
  if (id.includes("debian") || id.includes("ubuntu")) return `sudo apt install -y ${pick("debian")}`;
  return `Install these with your distribution's package manager: ${want
    .map((n) => (n === "tesseract-eng" ? "tesseract English language data" : n))
    .join(", ")}`;
}

module.exports = { PROGRAMS, missing, parseOsRelease, installCommand };
