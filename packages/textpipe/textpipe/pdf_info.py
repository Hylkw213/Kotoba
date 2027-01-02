"""What a PDF says about itself, without the leftovers.

The program that made a PDF often fills in its title and author: "Microsoft
Word - 10000.doc" by "Administrator". Those say nothing about the book. The
phone has the same rule for titles (`_title` in
`apps/mobile/lib/pdf/pdf_book.dart`).
"""

from __future__ import annotations

import re

from .language import one_line

_PRINTED_FROM = re.compile(r"^Microsoft (?:Office )?(?:Word|PowerPoint|Excel|Publisher)\s*-\s*", re.IGNORECASE)
_FILE_NAME = re.compile(r"\.(?:pdf|docx?|odt|tex|dvi|rtf|txt|indd|qxd|pptx?|xlsx?|pub|html?)$", re.IGNORECASE)
_NO_TITLE = re.compile(
    r"^(?:(?:untitled|document|presentation)(?:[\s-]*\d+)?|untitled document|no title|title"
    r"|(?:microsoft )?(?:word|powerpoint)(?: document| presentation)?"
    # The same in other languages, as Office and browsers fill them in.
    r"|présentation powerpoint|presentación de powerpoint|presentazione (?:standard )?di powerpoint"
    r"|apresentação do powerpoint|powerpoint[ -]präsentation"
    r"|dokument\s*\d*|documento\s*\d*|sans titre|sin título|senza titolo|sem título|unbenannt|ohne titel)$",
    re.IGNORECASE,
)
_NO_AUTHOR = re.compile(
    r"^(?:administrator|admin|user|owner|unknown|author|anonymous user|default user|(?:windows|microsoft office) user"
    r"|a valued microsoft customer|administrateur|administrador|amministratore|utilisateur|usuario|utente|benutzer)$",
    re.IGNORECASE,
)


def pdf_title(raw: str | None) -> str:
    """The title in a PDF's info, or "" when it is no title."""
    title = _PRINTED_FROM.sub("", one_line(raw or "")).strip()
    return "" if _FILE_NAME.search(title) or _NO_TITLE.match(title) else title


def pdf_author(raw: str | None) -> str:
    """The author in a PDF's info, or "" when it is only an account name."""
    author = one_line(raw or "")
    return "" if _NO_AUTHOR.match(author) else author
