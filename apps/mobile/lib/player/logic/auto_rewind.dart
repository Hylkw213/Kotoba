// Auto-rewind on resume. Pure Dart (no Flutter imports); the wiring is in
// player_controller.dart. Spec: docs/archive/listening-features-plan.md section 1.

/// Resuming a book from its saved position in a new session.
const newSessionRewindMs = 20000;

/// How far to jump back (wall-clock ms) for a pause of [pausedMs]. A new
/// session (the book was just opened) always rewinds the longest.
int rewindFor(int pausedMs, {bool newSession = false}) {
  if (newSession) return newSessionRewindMs;
  if (pausedMs >= 60 * 60000) return 20000;
  if (pausedMs >= 5 * 60000) return 10000;
  if (pausedMs >= 10000) return 3000;
  return 0;
}

/// The time to resume from: [rewindMs] before [positionMs], never before
/// [chapterStartMs] (when known) or 0. [snap] may move the spot earlier
/// (to the start of a sentence); it can never move it forward or out of the
/// chapter. Null when there is nothing to do.
int? rewindTargetMs({
  required int positionMs,
  required int rewindMs,
  int? chapterStartMs,
  int Function(int ms)? snap,
}) {
  if (rewindMs <= 0) return null;
  final floor = chapterStartMs == null || chapterStartMs > positionMs
      ? 0
      : chapterStartMs;
  var t = positionMs - rewindMs;
  if (t < floor) t = floor;
  if (snap != null) {
    final s = snap(t);
    if (s < t) t = s;
    if (t < floor) t = floor;
  }
  return t < positionMs ? t : null;
}

enum _Phase { fresh, playing, paused, moved }

/// Tracks what happened since playback last ran, to decide the rewind at the
/// next resume: `fresh` = the book was just opened, `paused` = paused at a
/// time, `moved` = the user picked a spot while paused (no rewind).
class ResumeTracker {
  _Phase _phase = _Phase.fresh;
  DateTime? _pausedAt;

  /// Playback stopped (any reason) at [now].
  void paused(DateTime now) {
    if (_phase == _Phase.playing) {
      _phase = _Phase.paused;
      _pausedAt = now;
    }
  }

  /// A seek, skip or other position change by the user.
  void moved() {
    if (_phase != _Phase.playing) _phase = _Phase.moved;
  }

  /// Playback is running.
  void playing() => _phase = _Phase.playing;

  /// Wall-clock ms to rewind if playback resumes at [now].
  int rewindMs(DateTime now) {
    switch (_phase) {
      case _Phase.fresh:
        return rewindFor(0, newSession: true);
      case _Phase.paused:
        return rewindFor(now.difference(_pausedAt!).inMilliseconds);
      case _Phase.playing:
      case _Phase.moved:
        return 0;
    }
  }

  bool get isFresh => _phase == _Phase.fresh;
}
