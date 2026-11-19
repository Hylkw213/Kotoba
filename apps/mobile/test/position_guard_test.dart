import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/player/logic/position_guard.dart';

void main() {
  group('consistentChunk', () {
    test('index and tag agree', () {
      expect(
        consistentChunk(first: 10, last: 14, currentIndex: 2, tag: 12),
        12,
      );
    });
    test('stale sequence (tag one behind the index) is rejected', () {
      expect(
        consistentChunk(first: 10, last: 14, currentIndex: 2, tag: 11),
        isNull,
      );
    });
    test('index outside the playlist or no index is rejected', () {
      expect(
        consistentChunk(first: 10, last: 14, currentIndex: 5, tag: null),
        isNull,
      );
      expect(
        consistentChunk(first: 10, last: 14, currentIndex: null, tag: 10),
        isNull,
      );
      expect(
        consistentChunk(first: -1, last: -1, currentIndex: 0, tag: 0),
        isNull,
      );
    });
    test('untagged source falls back to the index', () {
      expect(consistentChunk(first: 3, last: 5, currentIndex: 1, tag: null), 4);
    });
  });

  group('PositionJumpFilter', () {
    test('drops the alternating flicker, keeps forward playback', () {
      final f = PositionJumpFilter();
      var t = 0;
      final out = <int>[];
      for (final ms in [1651727, 1639386, 1651730, 1639389, 1651735, 1639403]) {
        t += 200;
        if (f.accept(ms, t)) out.add(ms);
      }
      expect(out, [1651727, 1651730, 1651735]);
    });
    test('small backward steps pass', () {
      final f = PositionJumpFilter()..accept(10000, 0);
      expect(f.accept(9500, 100), isTrue);
    });
    test('a seek (reset) lets a big backward jump through', () {
      final f = PositionJumpFilter()..accept(100000, 0);
      f.reset(70000, 50);
      expect(f.accept(70010, 100), isTrue);
      f.reset();
      expect(f.accept(0, 120), isTrue);
    });
    test('after the window a backward jump is accepted', () {
      final f = PositionJumpFilter()..accept(100000, 0);
      expect(f.accept(50000, 1000), isFalse);
      expect(f.accept(50000, 3500), isTrue);
    });
  });
}
