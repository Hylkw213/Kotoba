"""Pulls Microsoft's C++ runtime DLLs out of a vc_redist.<arch>.exe, on Linux.

    python -I scripts/extract-vcredist.py <vc_redist.x64.exe> <out dir>

Run by scripts/fetch-windows-tools.sh for the Windows installer, which
ships them for the Python runtime (apps/desktop/src/runtime.js,
installVcRuntime): torch and other C++ wheels need msvcp140.dll,
vcomp140.dll etc., which a fresh Windows doesn't have.

vc_redist is a WiX Burn bundle: its payload is a cabinet appended to the
.exe (an MSI plus a cabinet of the files, named like msvcp140.dll_amd64).
This finds the appended cabinets by their MSCF header, unpacks them with
cabextract, then unpacks the inner cabinet holding the DLLs. Only the
runtime DLLs a program links against are copied (not MFC, AMP, or the
CLR's vccorlib), and each must be an x64 DLL.
"""

import os
import re
import struct
import subprocess
import sys
import tempfile

DLLS = [
    "concrt140.dll",
    "msvcp140.dll",
    "msvcp140_1.dll",
    "msvcp140_2.dll",
    "msvcp140_atomic_wait.dll",
    "msvcp140_codecvt_ids.dll",
    "vcomp140.dll",
    "vcruntime140.dll",
    "vcruntime140_1.dll",
    "vcruntime140_threads.dll",
]
MACHINE_X64 = 0x8664  # PE header Machine field


def pe_machine(data):
    return struct.unpack_from("<H", data, struct.unpack_from("<I", data, 0x3C)[0] + 4)[0]


def carve_cabinets(data, out_dir):
    """Writes every complete MSCF cabinet found in `data`; returns their paths."""
    found, i = [], 0
    while (i := data.find(b"MSCF\0\0\0\0", i)) >= 0:
        size = struct.unpack_from("<I", data, i + 8)[0]
        if 0 < size <= len(data) - i:
            path = os.path.join(out_dir, f"c{len(found)}.cab")
            with open(path, "wb") as f:
                f.write(data[i : i + size])
            found.append(path)
            i += size
        else:
            i += 4
    return found


def cabextract(cab, out_dir):
    subprocess.run(["cabextract", "-q", "-d", out_dir, cab], check=True, stderr=subprocess.DEVNULL)


def main():
    exe, out = sys.argv[1:3]
    dlls = DLLS
    wanted = re.compile(r"^(?P<name>[a-z0-9_]+\.dll)_(?:system_)?amd64$", re.I)
    with open(exe, "rb") as f:
        data = f.read()
    with tempfile.TemporaryDirectory() as tmp:
        outer = os.path.join(tmp, "outer")
        for cab in carve_cabinets(data, tmp):
            cabextract(cab, outer)
        inner = os.path.join(tmp, "inner")
        for name in sorted(os.listdir(outer)) if os.path.isdir(outer) else []:
            with open(os.path.join(outer, name), "rb") as f:
                is_cab = f.read(4) == b"MSCF"
            if is_cab:
                cabextract(os.path.join(outer, name), inner)
        got = {}
        for name in os.listdir(inner) if os.path.isdir(inner) else []:
            m = wanted.match(name)
            if m and m["name"].lower() in dlls:
                got[m["name"].lower()] = os.path.join(inner, name)
        missing = [d for d in dlls if d not in got]
        if missing:
            sys.exit(f"FAIL: {exe} has no {', '.join(missing)} for x64 (did the redist's layout change?)")
        blobs = {}
        for name, src in sorted(got.items()):
            with open(src, "rb") as f:
                blobs[name] = f.read()
            if pe_machine(blobs[name]) != MACHINE_X64:
                sys.exit(f"FAIL: {name} in {exe} isn't an x64 DLL (machine {pe_machine(blobs[name]):#x})")
        os.makedirs(out, exist_ok=True)
        for name, blob in blobs.items():
            with open(os.path.join(out, name), "wb") as g:
                g.write(blob)
            print(name)


if __name__ == "__main__":
    main()
