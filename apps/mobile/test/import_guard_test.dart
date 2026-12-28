// Fails when files of the app import each other in a circle, or when a part
// used by several screens imports a screen.
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';

/// Every file in lib/ and the files in lib/ it imports or exports.
Map<String, Set<String>> _imports() {
  final directive = RegExp(
    r'''^(?:import|export)\s+'([^']+)'(\s+if\s*\([^)]*\)\s*'([^']+)')?''',
    multiLine: true,
  );
  final out = <String, Set<String>>{};
  for (final f in Directory('lib').listSync(recursive: true)) {
    if (f is! File || !f.path.endsWith('.dart')) continue;
    final path = f.path.replaceAll('\\', '/');
    final from = Uri.parse(path);
    out[path] = {
      for (final m in directive.allMatches(f.readAsStringSync()))
        for (final to in [m[1]!, ?m[3]])
          if (to.startsWith('package:kotoba_companion/'))
            to.replaceFirst('package:kotoba_companion/', 'lib/')
          else if (!to.contains(':'))
            from.resolve(to).path,
    };
  }
  return out;
}

/// A circle, as the files along it; null when there is none.
List<String>? _circle(Map<String, Set<String>> imports) {
  final done = <String>{};
  List<String>? walk(String file, List<String> path) {
    final at = path.indexOf(file);
    if (at >= 0) return [...path.sublist(at), file];
    if (done.contains(file)) return null;
    for (final next in imports[file] ?? const <String>{}) {
      if (walk(next, [...path, file]) case final found?) return found;
    }
    done.add(file);
    return null;
  }

  for (final file in imports.keys) {
    if (walk(file, const []) case final found?) return found;
  }
  return null;
}

void main() {
  test('it finds the imports, and a circle in them', () {
    expect(_imports()['lib/main.dart'], contains('lib/app.dart'));
    expect(
      _circle({
        'a': {'b'},
        'b': {'c'},
        'c': {'b'},
      }),
      ['b', 'c', 'b'],
    );
  });

  test('no files import each other in a circle', () {
    expect(
      _circle(_imports()),
      isNull,
      reason: 'move what both need into a file of its own, or hand it over',
    );
  });

  test('only screens (and the app itself) import screens', () {
    final bad = [
      for (final MapEntry(key: file, value: to) in _imports().entries)
        if (!file.startsWith('lib/screens/') && file != 'lib/app.dart')
          for (final t in to)
            if (t.startsWith('lib/screens/')) '$file imports $t',
    ];
    expect(bad, isEmpty, reason: 'hand it a callback, or move the part');
  });
}
