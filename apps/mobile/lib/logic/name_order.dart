// The order of titles and names in a list, as the desktop sorts them
// (`collator` in apps/web/src/lib/libraryGrouping.ts): case and accents don't
// count, and "Band 2" comes before "Band 10". Pure Dart.
import 'search_fold.dart';

final _part = RegExp(r'(\d+)|([\p{L}\p{M}]+)|[^]', unicode: true);
final _zeros = RegExp(r'^0+(?=\d)');

/// A name cut into signs (0), numbers (1) and words (2), which come in that
/// order.
typedef _Parts = List<(int, String)>;

_Parts _parts(String name) => [
  for (final m in _part.allMatches(foldForSearch(name)))
    if (m[1] case final number?)
      (1, number.replaceFirst(_zeros, ''))
    else
      (m[2] == null ? 0 : 2, m[0]!),
];

int _compare(_Parts a, _Parts b) {
  for (var i = 0; i < a.length && i < b.length; i++) {
    final (kind, x) = a[i];
    final (other, y) = b[i];
    if (kind != other) return kind - other;
    // Of two numbers the longer one is the higher.
    if (kind == 1 && x.length != y.length) return x.length - y.length;
    final c = x.compareTo(y);
    if (c != 0) return c;
  }
  return a.length - b.length;
}

/// Compares names for one sort; it reads each name once.
Comparator<String> nameOrder() {
  final read = <String, _Parts>{};
  _Parts of(String name) => read[name] ??= _parts(name);
  return (a, b) => _compare(of(a), of(b));
}
