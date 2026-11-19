// Guards against the player reporting a position that belongs to a
// neighbouring chunk while its playlist is being edited.

/// Which chunk the player is in, or null when the snapshot is inconsistent.
///
/// just_audio applies a playlist edit to the platform first and to its own
/// Dart-side sequence afterwards, so for a moment the index (new playlist)
/// and the sequence/tags (old playlist) disagree and name the neighbouring
/// chunk. [tag] (the chunk the sequence says is playing) and
/// `first + currentIndex` (the chunk the index says) agree only when the two
/// sides are in step; [first]/[last] bound the chunks the playlist holds.
int? consistentChunk({
  required int first,
  required int last,
  required int? currentIndex,
  required Object? tag,
}) {
  if (first < 0 || currentIndex == null) return null;
  final byIndex = first + currentIndex;
  if (byIndex < first || byIndex > last) return null;
  if (tag is int && tag != byIndex) return null;
  return byIndex;
}

/// Drops samples that jump backwards by more than [maxBackMs] within
/// [windowMs] of the last accepted one. Real playback never does that; a
/// real seek calls [reset] first, which accepts whatever comes next.
class PositionJumpFilter {
  PositionJumpFilter({this.maxBackMs = 1000, this.windowMs = 3000});

  final int maxBackMs;
  final int windowMs;
  int? _lastMs;
  int _lastAt = 0;

  /// True when [ms] (observed at [nowMs], wall clock) should be used.
  bool accept(int ms, int nowMs) {
    final last = _lastMs;
    if (last != null && ms < last - maxBackMs && nowMs - _lastAt < windowMs) {
      return false;
    }
    _lastMs = ms;
    _lastAt = nowMs;
    return true;
  }

  /// A deliberate move (seek, restart at a chunk): the next sample stands.
  void reset([int? ms, int nowMs = 0]) {
    _lastMs = ms;
    _lastAt = nowMs;
  }
}
