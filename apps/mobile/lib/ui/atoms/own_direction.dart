final _rightToLeft = RegExp(r'[\u0590-\u08ff\ufb1d-\ufdfc\ufe70-\ufefc]');

/// [text] of a book (a title, a quote) for a line of the app's own, with each
/// of its paragraphs in the direction of its own letters. Else the "!" of a
/// Hebrew title would stand at its beginning. Anything without Hebrew or
/// Arabic stays as it is.
String ownDirection(String text) => _rightToLeft.hasMatch(text)
    ? text.split('\n').map((l) => '\u2068$l\u2069').join('\n')
    : text;
