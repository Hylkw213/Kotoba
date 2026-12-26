// Text that shows nothing on screen. Pure Dart.

/// Whether [rune] draws nothing: white space, control and format characters
/// (zero-width spaces and joiners, direction marks, the byte order mark,
/// soft hyphens, tag characters), variation selectors, and the blank Hangul
/// fillers and Braille pattern. Dart's `trim()` keeps most of these, so a
/// title made only of them looked empty but wasn't (#275).
bool isInvisible(int rune) =>
    rune <= 0x20 ||
    (rune >= 0x7F && rune <= 0xA0) ||
    rune == 0xAD ||
    rune == 0x034F ||
    rune == 0x061C ||
    rune == 0x115F ||
    rune == 0x1160 ||
    rune == 0x1680 ||
    (rune >= 0x17B4 && rune <= 0x17B5) ||
    (rune >= 0x180B && rune <= 0x180F) ||
    (rune >= 0x2000 && rune <= 0x200F) ||
    (rune >= 0x2028 && rune <= 0x202F) ||
    (rune >= 0x205F && rune <= 0x206F) ||
    rune == 0x2800 ||
    rune == 0x3000 ||
    rune == 0x3164 ||
    (rune >= 0xFE00 && rune <= 0xFE0F) ||
    rune == 0xFEFF ||
    rune == 0xFFA0 ||
    (rune >= 0xFFF0 && rune <= 0xFFF8) ||
    (rune >= 0x1D173 && rune <= 0x1D17A) ||
    (rune >= 0xE0000 && rune <= 0xE0FFF);

/// [text] without the invisible characters at its ends; empty when nothing
/// in it shows.
String visibleText(String text) {
  final r = text.runes.toList();
  var a = 0, b = r.length;
  while (a < b && isInvisible(r[a])) {
    a++;
  }
  while (b > a && isInvisible(r[b - 1])) {
    b--;
  }
  return a == 0 && b == r.length ? text : String.fromCharCodes(r, a, b);
}

/// What to call a book: its [title] when any of it shows, else its
/// [filename], else "Untitled" -- never a blank line.
String bookTitle(String? title, String? filename) {
  final t = visibleText(title ?? '');
  if (t.isNotEmpty) return t;
  final f = visibleText(filename ?? '');
  return f.isNotEmpty ? f : 'Untitled';
}
