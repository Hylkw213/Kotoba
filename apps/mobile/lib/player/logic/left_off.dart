// "Where you left off" text and desktop-vs-phone comparison. Pure Dart.
import '../../protocol/models.dart';
import '../../protocol/stream_source.dart' show StreamBook;
import 'stream_plan.dart';
import 'sync_decision.dart';
import 'timeline_map.dart';

/// "Chapter · 1:02:03" (or just the time without chapters).
String whereLabel(int ms, TimelineMap? map) {
  final ch = map?.chapterTitleAt(ms);
  return [if (ch != null && ch.isNotEmpty) ch, formatHms(ms)].join(' · ');
}

/// Subtitle for downloads/mini player/book detail.
String leftOffSubtitle(int? ms, TimelineMap? map) => ms == null || ms <= 0
    ? 'Not started'
    : 'Left off at ${whereLabel(ms, map)}';

/// Library-card variant: "Listening: Chapter · 1:02:03 left off".
String listeningSubtitle(int? ms, TimelineMap? map) => ms == null || ms <= 0
    ? 'Not started'
    : 'Listening: ${whereLabel(ms, map)} left off';

/// The desktop's reading position mapped onto this export's timeline.
class DesktopPoint {
  const DesktopPoint({
    required this.ms,
    required this.chapterTitle,
    required this.newer,
  });
  final int ms;
  final String? chapterTitle;

  /// Desktop was active after the phone's last saved position.
  final bool newer;
}

/// Maps the desktop doc position to a [DesktopPoint] when it differs from
/// [localMs] by more than [thresholdMs]; null otherwise (or if unmappable).
DesktopPoint? desktopPoint({
  required TimelineMap? map,
  required DocSummary? doc,
  required int localMs,
  required DateTime? localUpdatedAt,
  int thresholdMs = 30000,
}) {
  if (map == null || doc == null || doc.positionSentenceId == null) return null;
  final ms = map.msForSentenceOrNext(
    doc.positionSentenceId!,
    doc.positionOffsetS,
  );
  if (ms == null || (ms - localMs).abs() <= thresholdMs) return null;
  final active = parseDesktopTime(doc.lastActiveAt);
  final newer =
      active != null &&
      (localUpdatedAt == null || active.isAfter(localUpdatedAt));
  return DesktopPoint(
    ms: ms,
    chapterTitle: map.chapterTitleAt(ms),
    newer: newer,
  );
}

/// The phone and the desktop stopped far apart in a book: the player asks
/// which one to continue from instead of picking silently.
class PositionChoice {
  const PositionChoice({
    required this.phoneMs,
    required this.desktopMs,
    required this.desktopNewer,
    required this.atDesktop,
    this.phoneChapter,
    this.desktopChapter,
  });
  final int phoneMs;
  final int desktopMs;
  final String? phoneChapter;
  final String? desktopChapter;

  /// The desktop was active after the phone last saved its position.
  final bool desktopNewer;

  /// The book opened at the desktop's position (else at the phone's).
  final bool atDesktop;
}

/// A [PositionChoice] when the phone has its own saved position and the
/// desktop a real (not just "start at") one, more than [thresholdMs] apart
/// on [map]. [startedMs] is where the player opened the book. Null when
/// there is nothing to choose between.
PositionChoice? positionChoice({
  required TimelineMap? map,
  required DocSummary? doc,
  required int? phoneMs,
  required DateTime? phoneUpdatedAt,
  required int startedMs,
  int thresholdMs = 30000,
}) {
  final sid = doc?.positionSentenceId;
  if (map == null || sid == null || phoneMs == null || phoneMs <= 0) {
    return null;
  }
  final desktopMs = map.msForSentenceOrNext(sid, doc!.positionOffsetS);
  if (desktopMs == null || (desktopMs - phoneMs).abs() <= thresholdMs) {
    return null;
  }
  final active = parseDesktopTime(doc.lastActiveAt);
  return PositionChoice(
    phoneMs: phoneMs,
    desktopMs: desktopMs,
    phoneChapter: map.chapterTitleAt(phoneMs),
    desktopChapter: map.chapterTitleAt(desktopMs),
    desktopNewer:
        active != null &&
        (phoneUpdatedAt == null || active.isAfter(phoneUpdatedAt)),
    atDesktop: (startedMs - desktopMs).abs() < (startedMs - phoneMs).abs(),
  );
}

/// Whether the left-off marker should still show: the user has not seeked
/// away from / played well past it.
bool markerStillRelevant({
  required int markerMs,
  required int positionMs,
  int toleranceMs = 5000,
}) => (positionMs - markerMs).abs() <= toleranceMs;

/// Where a downloaded export should start: the desktop's position when there
/// is no local one (never played) or the desktop was active after the local
/// one was saved; otherwise the local position (null: keep it).
int? desktopStartMs({
  required TimelineMap? map,
  required DocSummary? doc,
  required int? localMs,
  required DateTime? localUpdatedAt,
}) {
  if (map == null || doc == null || doc.resumeSentenceId == null) return null;
  final ms = map.msForSentenceOrNext(doc.resumeSentenceId!, doc.resumeOffsetS);
  if (ms == null) return null;
  if (localMs == null || localMs <= 0 || localUpdatedAt == null) return ms;
  final active = parseDesktopTime(doc.lastActiveAt);
  if (active != null && active.isAfter(localUpdatedAt)) return ms;
  return null;
}

/// The timeline a streamed / saved-parts book plays on, from its chunk list
/// and the durations known so far (the same construction the stream backend
/// starts from).
TimelineMap streamMapFor(List<StreamChunk> chunks, List<double?> durationsS) {
  final b = StreamBook.playable(chunks, durationsS);
  return TimelineMap(StreamTimeline(b.chunks, b.durationsS).toTimeline('-'));
}

/// Where playback of a book would start right now, as the label before Play
/// should show it: the exact decision the player makes on load
/// ([streamStartMs] for streamed / saved-parts books, [desktopStartMs] for
/// downloaded files). [doc] is the desktop's view of the book, null when
/// unknown / not connected, which leaves the phone's own position. Null:
/// nothing to show (not started).
int? restingPositionMs({
  required bool isStream,
  required TimelineMap? map,
  required DocSummary? doc,
  required int? localMs,
  required DateTime? localUpdatedAt,
}) {
  final local = localMs != null && localMs > 0 ? localMs : null;
  if (map == null || doc == null) return local;
  int ms;
  if (isStream) {
    ms = streamStartMs(
      map,
      doc,
      localMs: local,
      localUpdatedAt: localUpdatedAt,
    );
  } else {
    final dur = map.timeline.durationMs;
    var l = local ?? 0;
    if (dur > 0 && l >= dur - 1000) l = 0;
    ms =
        desktopStartMs(
          map: map,
          doc: doc,
          localMs: l,
          localUpdatedAt: localUpdatedAt,
        ) ??
        l;
    if (dur > 0 && ms > dur) ms = dur;
  }
  return ms > 0 ? ms : null;
}
