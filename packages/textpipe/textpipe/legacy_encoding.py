"""Text files from before Unicode, in an encoding that gives no clue about
itself: Windows-1251 (Russian), 1250 (Polish, Czech), 1254 (Turkish), CP949
(Korean), DOS 866 (Russian) and the like. Any of them can be read as any other, which makes
nonsense without an error, so each is judged by what its text would look like.
"""

from __future__ import annotations

import re

# The commonest letters (syllables, for Korean) of scripts that don't use
# the Latin one: half or more of a text, and far fewer in a wrong encoding.
_SCRIPTS = (
    (("cp1251", "koi8_u", "cp866"), "оеаинтсрвлкмдпу"),
    (("cp1253",), "αοιετσςνηυρπκμλάέίό"),
    (("cp1255",), "יוהלארתבשמנד"),
    (("cp1256",), "اليونتمرهبدةأ"),
    (("cp874",), "านรอกเงมยลวดทส่้ัีิ"),
)
_KOREAN = frozenset("이다는의에을를가고하은지도로한기사나어아그서있었해라자리시인니일을게만대들수보정으")

# The accented letters of languages in the Latin script. Two encodings that
# give the same text for a language don't compete: the first one wins.
_LATIN = (
    ("cp1252", ("äöüß", "àâæçèéêëîïôùûüÿœ", "áéíóúñüªº", "àáâãçéêíóôõúüªº", "àèéìíîòóù", "äåéèëïíóöü", "åäöé", "æøåéòóô", "áðéíóúýþæöø", "àçèéíïòóúü", "áäèéêëîïôöúû")),
    ("cp1250", ("ąćęłńóśźż", "áčďéěíňóřšťúůýž", "áäčďéíĺľňóôŕšťúýž", "áéíóöőúüű", "ăâîşţșț", "čćđšž", "äöüß")),
    ("cp1254", ("çğıöşüâîû",)),
    ("cp1257", ("ąčęėįšųūž", "āčēģīķļņšūž", "äõöüšž")),
    ("iso8859_2", ("ąćęłńóśźż", "áčďéěíňóřšťúůýž", "áéíóöőúüű", "ăâîşţ", "čćđšž")),
)
# Marks that are normal in a text in the Latin script, unless in a word.
_MARKS = frozenset("“”„‘’‚‹›«»–—…•·§©®™°€£¥¢†‡¡¿±×÷½¼¾¹²³´¨¦¬\u00a0\u00ad")
# ISO 8859-7 is Windows-1253 but for a few characters: what is Ά in one is ¶
# or a closing quote in the other.
_GREEK_ISO_RE = re.compile(rb"\xa1|(?<=[\xc0-\xfe])\xa2|\xb6(?=[\xc0-\xfe])")
_GREEK_WINDOWS_RE = re.compile(rb"[\x80-\x9f]|(?<![\xc0-\xfe])\xa2(?=[\xc0-\xfe])")
# Three letters outside ASCII in a row.
_RUN_RE = re.compile(rb"[\xa0-\xff]{3,}")


def _share(text: str, letters: str | frozenset[str]) -> float:
    return sum(text.count(c) for c in letters) / max(1, sum(c > "\x7f" for c in text))


def _misfits(text: str, languages: tuple[str, ...]) -> int:
    """How many of the characters outside ASCII aren't at home in the best
    fitting one of ``languages``."""
    odd = 0
    letters: dict[str, int] = {}
    for i, c in enumerate(text):
        if c <= "\x7f" or c == "İ":  # (its lower case is two characters)
            continue
        if c not in _MARKS:
            letters[c.lower()] = letters.get(c.lower(), 0) + 1
        elif c not in "’\u00ad":
            odd += text[i - 1 : i].isalpha() and text[i + 1 : i + 2].isalpha()
    return odd + min(sum(n for c, n in letters.items() if c not in language) for language in languages)


def decode_legacy(data: bytes) -> str | None:
    """The text of ``data``; ``None`` if nothing fits better than Windows-1252."""
    high = sum(b > 0x7F for b in data)
    if 2 * sum(map(len, _RUN_RE.findall(data))) > high:
        # Latin text has an accent here and there; this is another script.
        found = [
            (_share(data.decode(encoding, "replace"), letters), encoding)
            for encodings, letters in _SCRIPTS
            for encoding in encodings
        ]
        korean = data.decode("cp949", "replace")
        if korean.count("\ufffd") * 100 < len(korean):
            found.append((2 * _share(korean, _KOREAN), "cp949"))  # of 2350 syllables, not of 30 letters
        share, encoding = max(found)
        if share <= 0.4:
            return None
        if encoding == "cp1253" and len(_GREEK_ISO_RE.findall(data)) > len(_GREEK_WINDOWS_RE.findall(data)):
            encoding = "iso8859_7"
        return data.decode(encoding, "replace")

    texts = [(data.decode(encoding, "replace"), languages) for encoding, languages in _LATIN]
    misfits = [_misfits(text, languages) for text, languages in texts]
    fewest = min(misfits)
    # A foreign name in a text that is Windows-1252 isn't a reason.
    if misfits[0] < 2 or fewest * 5 > misfits[0] or fewest * 20 > high:
        return None
    return texts[misfits.index(fewest)][0]  # the first of equals
