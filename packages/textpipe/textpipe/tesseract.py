"""Tesseract over stdin/stdout, in place of pytesseract's temp files.

pytesseract writes the page image to a temp file and passes that path to
the `tesseract` program on its command line. On Windows a console
program's argv goes through the ANSI code page, so for a user whose temp
dir (under their profile) has a character outside it -- "Łukasz", "Пётр",
"山田" -- tesseract can't open the file and every OCR'd page comes back
empty. Here the PNG goes in on stdin and the result comes back on stdout:
no path is ever passed. The output matches pytesseract's `image_to_string`
and `image_to_data(output_type=Output.DICT)` (whose TSV parser is reused).
"""

from __future__ import annotations

import io
import subprocess
import sys

TESSERACT = "tesseract"


def _run(img, lang: str, *config: str) -> str:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    proc = subprocess.run(
        [TESSERACT, "stdin", "stdout", "-l", lang, *config],
        input=buf.getvalue(),
        capture_output=True,
        # No console window flashing up per page on Windows.
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"tesseract exited {proc.returncode}: {proc.stderr.decode('utf-8', 'replace').strip()[:300]}")
    # Windows' tesseract writes stdout in text mode (CRLF).
    return proc.stdout.decode("utf-8", "replace").replace("\r\n", "\n")


def image_to_string(img, lang: str) -> str:
    return _run(img, lang)


def image_to_data(img, lang: str) -> dict[str, list]:
    from pytesseract.pytesseract import file_to_dict

    return file_to_dict(_run(img, lang, "tsv"), "\t", -1)
