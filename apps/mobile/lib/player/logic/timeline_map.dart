// Time <-> segment <-> chapter mapping. Pure Dart (no Flutter imports).
import '../../protocol/models.dart';

/// Where a playback time falls in the segment list.
class SegmentHit {
  const SegmentHit(this.segment, this.offsetMs);
  final TimelineSegment segment;

  /// `max(0, t - segment.startMs)`.
  final int offsetMs;
}

/// Lookup helpers over a [Timeline].
///
/// Semantics: segments cover chunk audio only; the gaps between them are
/// holes. A time inside a gap belongs to the NEXT segment with offset 0;
/// chapters are contiguous.
class TimelineMap {
  TimelineMap(Timeline t, {this.partial = false})
    : timeline = t,
      segments = [...t.segments]
        ..sort((a, b) => a.startMs.compareTo(b.startMs)),
      chapters = [...t.chapters]
        ..sort((a, b) => a.startMs.compareTo(b.startMs));

  final Timeline timeline;

  /// The file has only some of the book's chapters: a place outside them has
  /// no place here (see [msForSentenceOrNext]).
  final bool partial;
  final List<TimelineSegment> segments;
  final List<TimelineChapter> chapters;

  /// Where in a segment a saved place is, in ms from its start, when that is
  /// known better than from the offset alone (the start of a sentence, or a
  /// voice of another length); null: use the offset.
  int? Function(TimelineSegment segment, String sentenceId, double offsetS)?
  place;

  bool get hasChapters => chapters.isNotEmpty;
  bool get hasSegments => segments.isNotEmpty;

  /// Segment for time [ms], or null when there are no segments. Past the last
  /// segment there is no "next": the last segment is returned.
  SegmentHit? locate(int ms) {
    if (segments.isEmpty) return null;
    // Last segment with startMs <= ms.
    var lo = 0, hi = segments.length - 1, idx = -1;
    while (lo <= hi) {
      final mid = (lo + hi) >> 1;
      if (segments[mid].startMs <= ms) {
        idx = mid;
        lo = mid + 1;
      } else {
        hi = mid - 1;
      }
    }
    if (idx < 0) return SegmentHit(segments.first, 0); // before the first
    final s = segments[idx];
    if (ms < s.endMs) return SegmentHit(s, ms - s.startMs);
    if (idx + 1 < segments.length) {
      return SegmentHit(segments[idx + 1], 0); // gap
    }
    return SegmentHit(s, ms - s.startMs); // after the last segment
  }

  /// The sentence that names a place in [segment]. A long sentence is split
  /// over several segments, and [msForSentence] (like the desktop) finds the
  /// first of them: a place in a later one is named by the first sentence
  /// that begins there. When none does (the middle of a very long sentence),
  /// or that is the last one (the api takes it for the end of the book),
  /// [sentenceId] itself.
  String anchorSentence(TimelineSegment segment, String sentenceId) {
    final i = segments.indexOf(segment);
    if (i < 1) return sentenceId;
    final before = segments[i - 1].sentenceIds;
    if (!before.contains(sentenceId)) return sentenceId;
    for (final id in segment.sentenceIds) {
      if (before.contains(id)) continue;
      final end = i == segments.length - 1 && id == segment.sentenceIds.last;
      return end ? sentenceId : id;
    }
    return sentenceId;
  }

  /// Reverse: time for a sentence id + offset, clamped into the segment.
  /// Null when the sentence is not in the timeline.
  int? msForSentence(String sentenceId, double offsetS) {
    for (final s in segments) {
      // Any sentence of the chunk maps to the chunk's segment: the api has
      // no per-sentence offsets, so [offsetS] (chunk-relative, as the desktop
      // stores it) is applied from the segment start.
      if (s.sentenceId == sentenceId || s.sentenceIds.contains(sentenceId)) {
        final off =
            place?.call(s, sentenceId, offsetS) ?? (offsetS * 1000).round();
        final len = s.endMs - s.startMs;
        return s.startMs + off.clamp(0, len < 0 ? 0 : len);
      }
    }
    return null;
  }

  /// Whether [sentenceId] is the last one: the book is finished there, as on
  /// the desktop (`reading_progress.is_last_read`).
  bool endsWith(String sentenceId) =>
      !partial &&
      segments.isNotEmpty &&
      segments.last.sentenceIds.lastOrNull == sentenceId;

  /// Like [msForSentence], but a sentence that is not in the timeline (e.g.
  /// skipped front matter) falls to the start of the nearest FOLLOWING
  /// segment in document order, or to the last one when nothing follows it
  /// (skipped notes at the end). Null for an id of another shape, or when the
  /// timeline is [partial].
  int? msForSentenceOrNext(String sentenceId, double offsetS) {
    final exact = msForSentence(sentenceId, offsetS);
    if (exact != null || partial) return exact;
    final target = _sentenceKey(sentenceId);
    if (target == null) return null;
    TimelineSegment? before;
    for (final s in segments) {
      final first = s.sentenceIds.isNotEmpty
          ? s.sentenceIds.first
          : s.sentenceId;
      final k = _sentenceKey(first);
      if (k == null) continue;
      if (_cmpKey(k, target) > 0) return s.startMs;
      before = s;
    }
    return before?.startMs;
  }

  /// Index of the chapter containing [ms] (clamped), -1 without chapters.
  int chapterIndexAt(int ms) {
    if (chapters.isEmpty) return -1;
    // The last chapter starting at or before [ms] (0 before the first);
    // a binary search, asked on every position tick.
    var lo = 0, hi = chapters.length - 1;
    while (lo < hi) {
      final mid = (lo + hi + 1) >> 1;
      if (chapters[mid].startMs <= ms) {
        lo = mid;
      } else {
        hi = mid - 1;
      }
    }
    return lo;
  }

  String? chapterTitleAt(int ms) {
    final i = chapterIndexAt(ms);
    return i < 0 ? null : chapters[i].title;
  }

  /// Start of the next chapter, null when in the last one / no chapters.
  int? nextChapterStartMs(int ms) {
    final i = chapterIndexAt(ms);
    if (i < 0 || i + 1 >= chapters.length) return null;
    return chapters[i + 1].startMs;
  }

  /// "Previous" like a music player: restart the current chapter unless we
  /// are within [restartWindowMs] of its start, then go to the one before.
  int? previousChapterStartMs(int ms, {int restartWindowMs = 3000}) {
    final i = chapterIndexAt(ms);
    if (i < 0) return null;
    if (ms - chapters[i].startMs > restartWindowMs || i == 0) {
      return chapters[i].startMs;
    }
    return chapters[i - 1].startMs;
  }

  /// End of the chapter containing [ms].
  int? chapterEndMsAt(int ms) {
    final i = chapterIndexAt(ms);
    return i < 0 ? null : chapters[i].endMs;
  }
}

/// `h:mm:ss` (or `m:ss` under an hour).
String formatHms(int ms) {
  final total = (ms < 0 ? 0 : ms) ~/ 1000;
  final h = total ~/ 3600, m = (total % 3600) ~/ 60, s = total % 60;
  String two(int v) => v.toString().padLeft(2, '0');
  return h > 0 ? '$h:${two(m)}:${two(s)}' : '$m:${two(s)}';
}

/// `b233:s1` -> (233, 1); null for ids of another shape.
List<int>? _sentenceKey(String id) {
  final m = RegExp(r'^b(\d+):s(\d+)$').firstMatch(id);
  if (m == null) return null;
  return [int.parse(m.group(1)!), int.parse(m.group(2)!)];
}

int _cmpKey(List<int> a, List<int> b) =>
    a[0] != b[0] ? a[0].compareTo(b[0]) : a[1].compareTo(b[1]);
