#!/usr/bin/env python3
"""Writes a release's release.json: which files it has, their size and
SHA-256, and the library schema the version uses (#318). The desktop app
reads it before it downloads anything (apps/desktop/src/updateinstall.js,
parseManifest), so the format here and there must match:

    {
      "version": "1.0.0",
      "schema": 46,
      "files": [
        {"name": "Kotoba-1.0.0-x86_64.AppImage", "kind": "appimage",
         "size": 123, "sha256": "<64 hex>"},
        ...
      ]
    }

`schema` is SCHEMA_VERSION from apps/api/app/db.py. A file's kind comes
from its name: .AppImage -> appimage, -setup.exe -> nsis, .deb -> deb,
.pacman -> pacman, .tar.gz -> tar.gz. Other files (SHA256SUMS.txt, an APK,
an old release.json) are left out. Two files of one kind are an error: the
app would only ever take the first.

    scripts/release-manifest.py DIR --version 1.0.0 [--require KIND,...]
        prints the manifest for the files in DIR (not in subfolders)
    scripts/release-manifest.py --dev-version RUN
        prints a test build's version: the next minor after
        apps/desktop/package.json's version, -dev.RUN (0.2.0 -> 0.3.0-dev.RUN)
    scripts/release-manifest.py --version-code VERSION
        prints the phone app's Android version code for a version (ADR 60)

Used by .github/workflows/package.yml (the release and test-build jobs);
a manual release runs the same. Tested by
apps/desktop/test/releasemanifest.test.js.
"""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DB_PY = REPO / "apps/api/app/db.py"
PACKAGE_JSON = REPO / "apps/desktop/package.json"

# Suffix -> kind, as updateinstall.js's KINDS. Longest suffixes first.
KINDS = [
    ("-setup.exe", "nsis"),
    (".AppImage", "appimage"),
    (".deb", "deb"),
    (".pacman", "pacman"),
    (".tar.gz", "tar.gz"),
]
# The names the app accepts (they become part of a URL and a path).
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(-dev\.\d+)?$")


def fail(msg):
    print(f"release-manifest: {msg}", file=sys.stderr)
    sys.exit(1)


def schema_version(db_py=DB_PY):
    # Read, not imported: importing app.db needs the api's dependencies.
    found = re.findall(r"^SCHEMA_VERSION\s*=\s*(\d+)\s*$", db_py.read_text(), re.M)
    if len(found) != 1:
        fail(f"expected one SCHEMA_VERSION = <n> line in {db_py}, found {len(found)}")
    return int(found[0])


def kind_of(name):
    for suffix, kind in KINDS:
        if name.endswith(suffix):
            return kind
    return None


def sha256(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def manifest(directory, version, require=(), db_py=DB_PY):
    if not VERSION_RE.match(version):
        fail(f"version {version!r} isn't x.y.z or x.y.z-dev.n")
    files = []
    seen = {}
    for path in sorted(Path(directory).iterdir()):
        kind = kind_of(path.name)
        if kind is None or not path.is_file():
            continue
        if not NAME_RE.match(path.name):
            fail(f"{path.name}: the app only accepts plain file names")
        if kind in seen:
            fail(f"two {kind} files: {seen[kind]} and {path.name}")
        seen[kind] = path.name
        size = path.stat().st_size
        if size <= 0:
            fail(f"{path.name} is empty")
        files.append({"name": path.name, "kind": kind, "size": size, "sha256": sha256(path)})
    missing = [k for k in require if k not in seen]
    if missing:
        fail(f"no {', '.join(missing)} file in {directory}")
    if not files:
        fail(f"no package files in {directory}")
    return {"version": version, "schema": schema_version(db_py), "files": files}


def dev_version(run, package_json=PACKAGE_JSON):
    version = json.loads(package_json.read_text())["version"]
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)$", version)
    if not m:
        fail(f"{package_json}: version {version!r} isn't x.y.z")
    return f"{m[1]}.{int(m[2]) + 1}.0-dev.{run}"


def version_code(version):
    """Android only installs a higher code over a lower one, so a test build's
    lies between the release before it and the one it leads to:
    (x*10000 + y*100 + z) * 10000, plus the run number, or 9999 for a release."""
    m = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:-dev\.(\d+))?", version)
    if not m:
        fail(f"version {version!r} isn't x.y.z or x.y.z-dev.n")
    x, y, z = int(m[1]), int(m[2]), int(m[3])
    n = 9999 if m[4] is None else int(m[4])
    if m[4] is not None and not 1 <= n <= 9998:
        fail(f"{version}: a test build's number must be 1 to 9998 to fit in Android's version code")
    # Android's highest version code is 2100000000.
    if x > 20 or y > 99 or z > 99:
        fail(f"{version} doesn't fit in Android's version code")
    return (x * 10000 + y * 100 + z) * 10000 + n


def main():
    p = argparse.ArgumentParser(description="Write a release's release.json (#318).")
    p.add_argument("dir", nargs="?", help="folder with the release's files")
    p.add_argument("--version", help="the release's version (x.y.z, or x.y.z-dev.n)")
    p.add_argument("--require", default="", help="comma-separated kinds that must be there")
    p.add_argument("--dev-version", type=int, metavar="RUN", help="print the test-build version for this run number")
    p.add_argument("--version-code", metavar="VERSION", help="print the phone app's Android version code for this version")
    a = p.parse_args()
    if a.version_code is not None:
        print(version_code(a.version_code))
        return
    if a.dev_version is not None:
        if a.dev_version < 1:
            fail("the run number must be 1 or more")
        print(dev_version(a.dev_version))
        return
    if not a.dir or not a.version:
        p.error("give DIR and --version (or --dev-version RUN)")
    known = {k for _, k in KINDS}
    require = [k for k in a.require.split(",") if k]
    for k in require:
        if k not in known:
            fail(f"unknown kind {k!r} (known: {', '.join(sorted(known))})")
    print(json.dumps(manifest(a.dir, a.version, require), indent=2))


if __name__ == "__main__":
    main()
