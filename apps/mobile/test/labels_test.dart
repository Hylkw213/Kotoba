import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/logic/labels.dart';

void main() {
  test('quoted keeps a normal name whole', () {
    expect(quoted('The Mill and the River'), '“The Mill and the River”');
    expect(quoted('  x.epub '), '“x.epub”');
  });

  test('quoted cuts a very long name (#189)', () {
    final q = quoted('A' * 30000);
    expect(q, '“${'A' * 59}…”');
    expect(quoted('${'b' * 58} tail of it').length, lessThanOrEqualTo(62));
  });

  test('quoted does not split a character made of two code units', () {
    final q = quoted('😀' * 100);
    expect(q, '“${'😀' * 59}…”');
  });
}
