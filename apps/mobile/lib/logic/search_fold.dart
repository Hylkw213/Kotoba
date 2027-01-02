// Case- and accent-insensitive text for search, as the desktop's
// `normalizeForSearch` (apps/web/src/lib/bookSearch.ts) gives: "Café" and
// "cafe" fold to the same text (#276). Pure Dart.
import 'package:unorm_dart/unorm_dart.dart' as unorm;

/// Letters with no accent to strip that are still written as a plain one.
const _more = {
  'ß': 'ss',
  'æ': 'ae',
  'œ': 'oe',
  'ø': 'o',
  'ł': 'l',
  'đ': 'd',
  'ı': 'i',
  // At the end of a word. JavaScript's toLowerCase makes it there itself.
  'ς': 'σ',
  '\u2018': "'",
  '\u2019': "'",
};

final _moreLetters = RegExp('[${_more.keys.join()}]');
final _accents = RegExp('[\u0300-\u036f]');
final _onlyAscii = RegExp(r'^[\x00-\x7f]*$');

/// [text] lowercased, with accents dropped: what a search compares.
String foldForSearch(String text) {
  if (_onlyAscii.hasMatch(text)) return text.toLowerCase();
  // What is left goes back together: が and 각 are letters of their own.
  return unorm
      .nfc(unorm.nfd(text).replaceAll(_accents, ''))
      .toLowerCase()
      .replaceAllMapped(_moreLetters, (m) => _more[m[0]]!);
}
