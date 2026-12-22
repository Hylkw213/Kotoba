// Code points <-> UTF-16 code units. Pure Dart.
import 'text_models.dart';

/// The desktop counts text in Unicode code points, a Dart string in UTF-16
/// code units. The two part after a character outside the basic plane (most
/// emoji): one more unit than point for each (#272).
///
/// Every offset in the data -- chunk and sentence ranges, italics, pictures,
/// word timings, the phone's own imports included -- is in code points. This
/// turns ones relative to a piece of text into indexes of the Dart string,
/// and back; use it wherever such an offset meets the string.
class CodePoints {
  CodePoints(String text) : _units = _unitsOf(text), _length = text.length;

  /// No offset to change: also for a chunk saved by an older phone import,
  /// which counted UTF-16 units (see [CodePoints.forChunk]).
  CodePoints._same(String text) : _units = null, _length = text.length;

  /// For a chunk's text. A chunk whose range is as long as its text in
  /// UTF-16 units, not in code points, was read in by an older phone
  /// version, which counted units: its offsets are left as they are.
  factory CodePoints.forChunk(TextChunk c) {
    final m = CodePoints(c.text);
    if (m._units != null &&
        c.charStart >= 0 &&
        c.charEnd - c.charStart == c.text.length) {
      return CodePoints._same(c.text);
    }
    return m;
  }

  /// `_units[p]`: the unit index of code point `p`; null when the text has
  /// no character outside the basic plane, so the two are the same.
  final List<int>? _units;
  final int _length;

  static List<int>? _unitsOf(String text) {
    if (!text.codeUnits.any((u) => u >= 0xD800 && u < 0xE000)) return null;
    final units = [0];
    for (final r in text.runes) {
      units.add(units.last + (r > 0xFFFF ? 2 : 1));
    }
    return units;
  }

  /// The text's length in code points.
  int get length => _units == null ? _length : _units.length - 1;

  /// The string index of code point [point], clamped to the text.
  int unit(int point) {
    final p = point < 0 ? 0 : (point > length ? length : point);
    return _units == null ? p : _units[p];
  }

  /// The code point at string index [unit] (inside a surrogate pair: that
  /// character), clamped to the text.
  int point(int unit) {
    final u = unit < 0 ? 0 : (unit > _length ? _length : unit);
    final units = _units;
    if (units == null) return u;
    var lo = 0, hi = units.length - 1;
    while (lo < hi) {
      final mid = (lo + hi + 1) >> 1;
      if (units[mid] <= u) {
        lo = mid;
      } else {
        hi = mid - 1;
      }
    }
    return lo;
  }
}
