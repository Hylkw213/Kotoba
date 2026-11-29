// Sleep-timer state machine. Pure Dart; the caller supplies the clock.

enum SleepMode { off, duration, endOfChapter }

class SleepTick {
  const SleepTick({this.remaining, this.volume = 1.0, this.expired = false});

  /// Wall-clock time left (null when off).
  final Duration? remaining;

  /// Volume multiplier 0..1 (fades linearly over the last [SleepTimerState.fade]).
  final double volume;
  final bool expired;
}

class SleepTimerState {
  const SleepTimerState.off()
    : mode = SleepMode.off,
      duration = null,
      endsAt = null,
      chapterEndMs = null;
  SleepTimerState.after(Duration d, DateTime now)
    : mode = SleepMode.duration,
      duration = d,
      endsAt = now.add(d),
      chapterEndMs = null;
  const SleepTimerState.endOfChapter(int this.chapterEndMs)
    : mode = SleepMode.endOfChapter,
      duration = null,
      endsAt = null;

  static const fade = Duration(seconds: 10);

  /// Expire this long before the true chapter end so we do not overshoot.
  static const chapterEndSlack = Duration(milliseconds: 250);

  final SleepMode mode;
  final DateTime? endsAt;

  /// The originally requested duration (duration mode only).
  final Duration? duration;
  final int? chapterEndMs;

  bool get active => mode != SleepMode.off;

  SleepTick tick({
    required DateTime now,
    required int positionMs,
    double speed = 1.0,
  }) {
    final Duration remaining;
    switch (mode) {
      case SleepMode.off:
        return const SleepTick();
      case SleepMode.duration:
        remaining = endsAt!.difference(now);
      case SleepMode.endOfChapter:
        final leftMs = chapterEndMs! - positionMs;
        remaining = Duration(
          microseconds: (leftMs * 1000 / (speed <= 0 ? 1 : speed)).round(),
        );
    }
    final expired = mode == SleepMode.endOfChapter
        ? remaining <= chapterEndSlack
        : remaining <= Duration.zero;
    if (expired) {
      return const SleepTick(
        remaining: Duration.zero,
        volume: 0,
        expired: true,
      );
    }
    final v = remaining >= fade
        ? 1.0
        : remaining.inMicroseconds / fade.inMicroseconds;
    return SleepTick(remaining: remaining, volume: v.clamp(0.0, 1.0));
  }
}
