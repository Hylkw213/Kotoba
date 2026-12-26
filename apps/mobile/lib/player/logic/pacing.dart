/// How fast a book is read to someone learning its language (#325), as on the
/// desktop (`apps/web/src/player/pacing.ts`). The voice only gets slower:
/// silences between words were tried, and with the soft noise under a voice
/// each of them sounds as if it drops out.
library;

import 'dart:math' as math;

enum Pace {
  slowest('Very slow', 'Much slower. For your first steps.', 0.6),
  slow('Slow', 'Slower, so you can follow each word. Around A1–A2.', 0.75),
  relaxed('Relaxed', 'A little slower. Around A2–B1.', 0.9),
  normal('Normal', 'As the voice reads it. Around B1–B2.', 1),
  fast('Fast', 'Faster than normal, to train your ear. From B2.', 1.25);

  const Pace(this.label, this.hint, this.speed);
  final String label, hint;

  /// Times the speed the user chose for the book.
  final double speed;
}

/// The turtle button: one sentence again, first slowly, then slower still,
/// then slowly again...
enum Turtle {
  slow(0.7),
  slower(0.5);

  const Turtle(this._times);
  final double _times;

  /// The speed for a book read at [book]: slower than that when it is slow
  /// itself, but never too slow to understand.
  double speedFor(double book) =>
      math.max(0.4, (math.min(1, book) * _times * 100).round() / 100);
}
