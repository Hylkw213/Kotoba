#!/usr/bin/env python3
"""Checks that a Windows .exe carries the signature a release should have.

    scripts/check-windows-signature.py <setup.exe> [publisher]

It fails when the file isn't signed, was changed after it was signed, names
another publisher (default: SignPath Foundation, docs/code-signing-policy.md)
or has no timestamp, without which the signature stops being valid when the
certificate expires.

This catches publishing the wrong file. It does NOT verify the certificate
chain or the signature's cryptography; Windows does that (the file's
Properties > Digital Signatures). Standard library only.
"""

import hashlib
import struct
import sys

# DER-encoded object ids of the two kinds of timestamp in a signature.
TIMESTAMPS = (
    bytes.fromhex("060a2b060104018237030301"),  # 1.3.6.1.4.1.311.3.3.1 (RFC 3161)
    bytes.fromhex("06092a864886f70d010906"),  # 1.2.840.113549.1.9.6 (older)
)


def problem(data: bytes, publisher: str) -> str | None:
    """What is wrong with the signature of the .exe in `data`, or None."""
    try:
        pe = struct.unpack_from("<I", data, 0x3C)[0]
        if data[:2] != b"MZ" or data[pe : pe + 4] != b"PE\0\0":
            return "not a Windows executable"
        optional = pe + 24
        magic = struct.unpack_from("<H", data, optional)[0]
        # The data directories start later in a 64-bit file; entry 4 is the
        # signature's (file offset, size).
        entry = optional + (112 if magic == 0x20B else 96) + 4 * 8
        start, size = struct.unpack_from("<II", data, entry)
    except struct.error:
        return "not a Windows executable"
    if not start or not size:
        return "not signed"
    if start + size != len(data):
        return "data after the signature, or a truncated file"

    # What Authenticode hashes: everything but the checksum, the directory
    # entry above and the signature itself.
    checksum = optional + 64
    digest = hashlib.sha256()
    digest.update(data[:checksum])
    digest.update(data[checksum + 4 : entry])
    digest.update(data[entry + 8 : start])
    signature = data[start:]
    if digest.digest() not in signature:
        return "changed after it was signed (or not signed with SHA-256)"
    if publisher.encode() not in signature:
        return f"not signed by {publisher}"
    if not any(oid in signature for oid in TIMESTAMPS):
        return "the signature has no timestamp"
    return None


def main() -> int:
    if len(sys.argv) not in (2, 3):
        print(__doc__, file=sys.stderr)
        return 2
    path = sys.argv[1]
    publisher = sys.argv[2] if len(sys.argv) == 3 else "SignPath Foundation"
    with open(path, "rb") as f:
        wrong = problem(f.read(), publisher)
    if wrong:
        print(f"FAIL: {path}: {wrong}", file=sys.stderr)
        return 1
    print(f"OK: {path} is signed by {publisher}, with a timestamp")
    return 0


if __name__ == "__main__":
    sys.exit(main())
