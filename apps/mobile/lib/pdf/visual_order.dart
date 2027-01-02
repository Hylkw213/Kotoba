/// Hebrew and Arabic in a PDF: its characters stand in the order they are
/// drawn, from left to right, so such a line reads backwards.
library;

// Hebrew to Arabic Extended-A, and the joined forms of both that older files
// have in place of the letters.
const _rtl =
    r'\u05be\u05c0\u05c3\u05c6\u05d0-\u05f4\u0608\u060b\u060d\u061b-\u064a'
    r'\u066d-\u066f\u0671-\u06d5\u06e5\u06e6\u06ee\u06ef\u06fa-\u08ff'
    r'\ufb1d\ufb1f-\ufb28\ufb2a-\ufdfc\ufe70-\ufefc';
const _ltr = '(?![$_rtl])\\p{L}';
final _rtlChar = RegExp('[$_rtl]');
final _ltrChar = RegExp(_ltr, unicode: true);
final _mark = RegExp(r'\p{Mn}', unicode: true);
final _markBehind = RegExp(r'\p{Mn}(?=$|[\s\p{P}])', unicode: true);

/// What stays left to right in a line from right to left: words of another
/// script with what is between them ("Windows 3.1"), and numbers ("-50%").
final _forward = RegExp(
  '(?:\\p{Nd}[\\p{Nd}.,-]*)?$_ltr(?:[^$_rtl]*(?![$_rtl])[\\p{L}\\p{Nd}])?'
  r'|[#$£€₪+-]?\p{Nd}+(?:[.,:/-]\p{Nd}+)*[%°]?',
  unicode: true,
);

/// From the first to the last such letter without another script between.
final _backward = RegExp(
  '\\p{Mn}*[$_rtl](?:(?:(?!$_ltr)[^])*[$_rtl])?\\p{Mn}*',
  unicode: true,
);

const _mirrored = {
  '(': ')', ')': '(', '[': ']', ']': '[', '{': '}', '}': '{', //
  '<': '>', '>': '<', '«': '»', '»': '«', '‹': '›', '›': '‹',
};

bool hasRightToLeft(String text) => _rtlChar.hasMatch(text);

/// Whether [texts] are mostly in a script from right to left.
bool mostlyRightToLeft(Iterable<String> texts) {
  var rtl = 0, ltr = 0;
  for (final t in texts) {
    rtl += _rtlChar.allMatches(t).length;
    ltr += _ltrChar.allMatches(t).length;
  }
  return rtl > ltr;
}

/// [text], a line as it is drawn from left to right, in the order it is read.
/// [rightToLeft]: the book runs that way; else the line decides.
String readingOrder(String text, {required bool rightToLeft}) {
  if (!hasRightToLeft(text)) {
    // ".1984" at the end of a paragraph, but not a line of English.
    return rightToLeft && !_ltrChar.hasMatch(text) ? _reversed(text) : text;
  }
  if (rightToLeft || mostlyRightToLeft([text])) return _reversed(text);
  return text.replaceAllMapped(_backward, (m) => _reversed(m[0]!));
}

/// The other way around: [text] as its characters are drawn, from left to
/// right, a vowel sign before its letter.
String drawingOrder(String text) => _reversed(text, after: false);

String _reversed(String text, {bool? after}) {
  // Some files have the vowel signs of a letter before it, others after it:
  // then a word can end in one.
  after ??= _markBehind.hasMatch(text);
  final out = <String>[];
  void back(String s) {
    final chars = <String>[];
    for (final r in s.runes) {
      final c = String.fromCharCode(r);
      if (after! && chars.isNotEmpty && _mark.hasMatch(c)) {
        chars.last += c;
      } else {
        chars.add(_mirrored[c] ?? c);
      }
    }
    out.addAll(chars);
  }

  var at = 0;
  for (final m in _forward.allMatches(text)) {
    back(text.substring(at, m.start));
    out.add(m[0]!);
    at = m.end;
  }
  back(text.substring(at));
  return out.reversed.join();
}

final _arabic = RegExp(r'[\u0600-\u06ff\ufb50-\ufdfc\ufe70-\ufefc]');

bool isArabic(String text) => _arabic.hasMatch(text);

final _hebrew = RegExp(r'[\u05d0-\u05ea]');
final _urdu = RegExp(r'[\u0679\u0688\u0691\u06d2]');
final _persian = RegExp(r'[\u067e\u0686\u0698\u06af]');

/// The language of a book from right to left that doesn't name it, by its
/// letters; without one its text would be laid out from left to right.
String languageByScript(Iterable<String> texts) {
  final text = texts.join(' ');
  int count(RegExp r) => r.allMatches(text).length;
  final arabic = count(_arabic);
  if (count(_hebrew) >= arabic) return 'he';
  if (count(_urdu) * 200 > arabic) return 'ur';
  return count(_persian) * 200 > arabic ? 'fa' : 'ar';
}
