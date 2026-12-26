/// Splits a paragraph of a book into sentences, on the phone itself.
///
/// Simpler than the desktop's model, but knows what matters when listening:
/// "Mr. Smith" and `"What?" he said` stay whole.
library;

// French sets a (no-break) space before a closing guillemet: « Oui. » (#274).
// ؟ and ۔ are the Arabic question mark and the Urdu full stop.
final _end = RegExp(
  r'''(?:[.!?…؟۔]+(?:[ \u00a0\u202f\u2009]?[»›]|["'”’)\]])*(?=\s)|[。！？]+[」』）”’]*)''',
);
final _space = RegExp(r'\s');
final _opening = RegExp(r'''[\s"'“‘„«‹(\[¿¡—–-]''');
final _lower = RegExp(r'\p{Ll}', unicode: true);
final _initial = RegExp(r'^\p{Lu}$', unicode: true);
final _letter = RegExp(r'^\p{L}$', unicode: true);
// "z. B.", "d. h.", "u. a.": a letter and a dot, a space, another one.
final _nextAbbreviation = RegExp(r'\p{L}\.', unicode: true);
final _digits = RegExp(r'^\d+$');

/// Words that come before a name or number: their dot ends no sentence.
const _titles = {
  'mr', 'mrs', 'ms', 'dr', 'prof', 'st', 'rev', 'hon', 'capt', 'col', //
  'gen', 'lt', 'sgt', 'messrs', 'mme', 'mlle', 'vs', 'cf', 'e.g', 'i.e',
  'viz', 'ca',
  // Dutch, German, French, Spanish
  'dhr', 'mevr', 'mej', 'drs', 'ir', 'mw', 'bijv', 'nl', 'hr', 'fr', 'frl',
  'bzw', 'z.b', 'd.h', 'sr', 'sra', 'srta', 'ud', 'uds',
};

/// The same, but only before a number ("No." can be a whole sentence).
const _beforeNumber = {
  'no', 'nos', 'nr', 'vol', 'fig', 'p', 'pp', 'ch', 'art', 'blz', 'bd', //
};
final _digit = RegExp(r'\d');

/// The sentences of [text] as ranges, without the space around them.
List<(int, int)> bookSentences(String text, {String? language}) {
  final out = <(int, int)>[];
  void add(int a, int b) {
    while (a < b && _space.hasMatch(text[a])) {
      a++;
    }
    while (b > a && _space.hasMatch(text[b - 1])) {
      b--;
    }
    if (b > a) out.add((a, b));
  }

  final ordinals = RegExp(
    r'^(de|da|nb|nn|no|fi|cs|hu|pl)\b',
  ).hasMatch(language?.toLowerCase() ?? '');
  var from = 0;
  for (final m in _end.allMatches(text)) {
    if (!_ends(text, from, m, ordinals)) continue;
    add(from, m.end);
    from = m.end;
  }
  add(from, text.length);
  return out;
}

bool _ends(String text, int from, Match m, bool ordinals) {
  var next = m.end;
  while (next < text.length && _opening.hasMatch(text[next])) {
    next++;
  }
  // It goes on: `"Why?" she asked`, "etc. and".
  if (next < text.length && _lower.hasMatch(text[next])) return false;
  if (m[0] != '.') return true;
  final space = text.lastIndexOf(RegExp(r'[\s("“‘\[—]'), m.start);
  final word = text.substring(space < from ? from : space + 1, m.start);
  if (_titles.contains(word.toLowerCase())) return false;
  if (_beforeNumber.contains(word.toLowerCase()) &&
      next < text.length &&
      _digit.hasMatch(text[next])) {
    return false;
  }
  if (_letter.hasMatch(word) &&
      _nextAbbreviation.matchAsPrefix(text, next) != null) {
    return false; // z. B. (#274)
  }
  if (_initial.hasMatch(word) && word != 'I') return false; // J. Smith
  return !(ordinals && _digits.hasMatch(word)); // am 3. Oktober
}
