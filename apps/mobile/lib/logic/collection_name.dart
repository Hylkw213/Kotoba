// Names of collections, with the computer's rules (`_clean` and `_check_free`
// in apps/api/app/routers/collections.py). Pure Dart.
import 'package:unorm_dart/unorm_dart.dart' as unorm;

/// [name] as it is kept: single spaces, at most 100 characters.
String cleanCollectionName(String name) => String.fromCharCodes(
  name
      .split(RegExp(r'\s+'))
      .where((w) => w.isNotEmpty)
      .join(' ')
      .runes
      .take(100),
);

/// Where Python's `casefold` goes further than lower case, for letters that
/// are still written.
const _folds = {
  'ß': 'ss',
  'ς': 'σ',
  'ſ': 's',
  'ŉ': 'ʼn',
  'ﬀ': 'ff',
  'ﬁ': 'fi',
  'ﬂ': 'fl',
  'ﬃ': 'ffi',
  'ﬄ': 'ffl',
};

/// What two names share when they count as one name: the case doesn't matter,
/// nor how an é is stored. "Cafe" and "Café" are two names.
String collectionNameKey(String name) {
  // Not Dart's: that makes a plain i of it.
  final lower = unorm.nfc(name).replaceAll('İ', 'i\u0307').toLowerCase();
  return unorm.nfc(lower.split('').map((c) => _folds[c] ?? c).join());
}
