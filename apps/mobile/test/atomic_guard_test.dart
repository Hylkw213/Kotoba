// Fails when a screen builds a dialog, sheet, snackbar or colour by hand
// instead of using the parts in lib/ui/, or a gap off the spacing scale
// (docs/ui-atomic-design.md).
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
    r'\bcircular\(\d',
  ),
  'a progress bar or spinner (use ProgressLine, TaskProgress or Loading)':
      RegExp(r'\b(Linear|Circular)ProgressIndicator\('),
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

  test('gaps come from Space (theme/tokens.dart)', () {
    // Up to 40, the end of the scale: past it a number is a size of its own.
    final number = RegExp(r"(?<![\w.$'])(\d+(?:\.\d+)?)(?![\w.'])");
    bool raw(String args) => number
        .allMatches(args)
        .map((m) => double.parse(m[1]!))
        .any((n) => n > 1 && n <= 40);
    final insets = RegExp(r'EdgeInsets(?:Directional)?\.\w+\(');
    final gaps = [
      RegExp(r'\bSizedBox\((?:width|height): ([\d.]+)\)'),
      RegExp(r'\b(?:spacing|\w+Spacing): ([\d.]+)'),
    ];
    final bad = <String>[];
    for (final f in Directory('lib').listSync(recursive: true)) {
      if (f is! File || !f.path.endsWith('.dart')) continue;
      final path = f.path.replaceAll('\\', '/');
      if (path.startsWith('lib/theme/')) continue;
      final text = f.readAsStringSync();
      void add(int at, String what) => bad.add(
        '$path:${'\n'.allMatches(text.substring(0, at)).length + 1}: $what',
      );
      for (final m in insets.allMatches(text)) {
        var end = m.end;
        for (var depth = 1; depth > 0; end++) {
          if (text[end] == '(') depth++;
          if (text[end] == ')') depth--;
        }
        if (raw(text.substring(m.end, end))) {
          add(m.start, text.substring(m.start, end));
        }
      }
      for (final re in gaps) {
        for (final m in re.allMatches(text)) {
          if (raw(m[1]!)) add(m.start, m[0]!);
        }
      }
    }
    expect(bad, isEmpty, reason: 'Space.s1 ... s11\n${bad.join('\n')}');
  });

  test('every part has a test in ui_parts_test.dart', () {
    final tests = File('test/ui_parts_test.dart').readAsStringSync();
    final missing = <String>[];
    for (final f in Directory('lib/ui').listSync(recursive: true)) {
      if (f is! File || !f.path.endsWith('.dart')) continue;
      final parts = RegExp(
        r'^(?:class|Future<[^\n]*>) ([A-Za-z]\w*)[ <(]',
        multiLine: true,
      ).allMatches(f.readAsStringSync()).map((m) => m[1]!);
      missing.addAll(parts.where((p) => !tests.contains(RegExp('\\b$p\\b'))));
    }
    expect(missing, isEmpty);
  });
}
