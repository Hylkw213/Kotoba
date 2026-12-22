import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/protocol/pair_uri.dart';

final fp = 'ab' * 32;
String uri({String v = '2', String? f, String code = 'abc_-123'}) =>
    'kotoba-pair:?v=$v&id=desk-1&name=My%20PC&fp=${f ?? fp}&code=$code';

void main() {
  test('parses a valid v2 link', () {
    final p = PairUri.parse(uri());
    expect(p.id, 'desk-1');
    expect(p.name, 'My PC');
    expect(p.fp, fp);
    expect(p.code, 'abc_-123');
  });

  test('tolerates surrounding whitespace and uppercase fp', () {
    expect(PairUri.parse('  ${uri(f: fp.toUpperCase())}\n').fp, fp);
  });

  test('v1 links get an "update Kotoba" message', () {
    expect(
      () => PairUri.parse(
        'kotoba-pair:?v=1&id=a&name=b&hosts=10.0.0.1&port=47800&fp=$fp&code=c',
      ),
      throwsA(
        isA<FormatException>().having(
          (e) => e.message,
          'message',
          contains('Update Kotoba on your computer'),
        ),
      ),
    );
  });

  for (final damaged in {
    'cut off mid-character': 'kotoba-pair:?v=2&name=%E0%A4',
    'cut off mid-escape': 'kotoba-pair:?v=2&id=a&name=%E0%A&fp=$fp&code=c',
    'not UTF-8': '${uri()}&extra=%FF',
    'damaged version': 'kotoba-pair:?v=%E0',
  }.entries) {
    test('a link ${damaged.key} says it is damaged (#273)', () {
      expect(
        () => PairUri.parse(damaged.value),
        throwsA(
          isA<FormatException>().having(
            (e) => e.message,
            'message',
            PairUri.damaged,
          ),
        ),
      );
    });
  }

  for (final bad in {
    'wrong scheme': 'https://example.com/?v=2',
    'unknown version': uri(v: '3'),
    'short fp': uri(f: 'abcd'),
    'non hex fp': uri(f: 'zz' * 32),
    'no code': 'kotoba-pair:?v=2&id=a&name=b&fp=$fp',
    'garbage': 'hello',
  }.entries) {
    test('rejects ${bad.key}', () {
      expect(() => PairUri.parse(bad.value), throwsFormatException);
    });
  }
}
