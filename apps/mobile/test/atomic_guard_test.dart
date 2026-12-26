// Fails when a screen builds a dialog, sheet, snackbar or colour by hand
// instead of using the parts in lib/ui/ (docs/ui-atomic-design.md).
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';

/// What only lib/ui/ (and the theme, for colours) may write.
final _rules = <String, RegExp>{
  'AlertDialog/showDialog (use showConfirmDialog or showTextInputDialog)':
      RegExp(r'\bAlertDialog\(|\bshowDialog\b'),
  'showModalBottomSheet (use showSheet)': RegExp(r'\bshowModalBottomSheet\b'),
  'SnackBar( (use showMessage or messageSnackBar)': RegExp(
    r'(?<![\w.])(const\s+)?SnackBar\(',
  ),
  'SnackBarAction (give showMessage an actionLabel)': RegExp(
    r'\bSnackBarAction\b',
  ),
  'a hex colour (colours come from the theme)': RegExp(r'\bColor\(0x'),
  'a corner from the scale (use Radii from theme/tokens.dart)': RegExp(
    r'\bcircular\((2|4|6|8|12)\)',
  ),
  'a ButtonStyle (use or add a button in lib/ui/atoms/buttons.dart)': RegExp(
    r'\bButtonStyle\(|\.styleFrom\(',
  ),
};

void main() {
  test('screens use the parts in lib/ui/', () {
    final bad = <String>[];
    for (final f in Directory('lib').listSync(recursive: true)) {
      if (f is! File || !f.path.endsWith('.dart')) continue;
      final path = f.path.replaceAll('\\', '/');
      if (path.startsWith('lib/ui/') || path.startsWith('lib/theme/')) {
        continue;
      }
      final lines = f.readAsLinesSync();
      for (var i = 0; i < lines.length; i++) {
        final line = lines[i];
        if (line.trimLeft().startsWith('//')) continue;
        _rules.forEach((what, re) {
          if (re.hasMatch(line)) bad.add('$path:${i + 1}: $what');
        });
      }
    }
    expect(bad, isEmpty, reason: bad.join('\n'));
  });
}
