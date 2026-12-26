// The paces and the turtle for language learners (#325).
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/player/logic/pacing.dart';

void main() {
  test('each pace is faster than the one before it', () {
    final speeds = [for (final p in Pace.values) p.speed];
    expect(speeds, [...speeds]..sort());
  });

  test('the turtle is slower than the book, but not too slow to follow', () {
    expect(Turtle.slow.speedFor(1), 0.7);
    expect(Turtle.slower.speedFor(1), 0.5);
    expect(Turtle.slow.speedFor(1.5), 0.7);
    expect(Turtle.slow.speedFor(0.75), lessThan(0.75));
    expect(Turtle.slower.speedFor(0.6), 0.4);
  });
}
