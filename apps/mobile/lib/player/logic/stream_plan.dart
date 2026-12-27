// Streaming playback planning: chunk timeline (estimates for chunks the
// desktop has not synthesized yet), position <-> chunk mapping, which chunks
// to ask the desktop for next, poll backoff and status texts. Pure Dart.
import '../../protocol/book_text.dart';
import '../../protocol/models.dart';
import 'timeline_map.dart';
import 'sync_decision.dart';

/// Speaking rate used for chunks with no known duration and nothing to learn
/// from yet (characters per second of audio; ~ 180 wpm).
const defaultCharsPerSecond = 15.0;

/// How many chunks past the current one are kept prioritized on the desktop.
const kPriorityAhead = 6;

/// Where playback of a streamed book is.
class ChunkPosition {
  const ChunkPosition(this.index, this.offsetMs);
  final int index;
  final int offsetMs;
}

/// The whole book as one virtual timeline: chunk audio back to back, real
/// durations where the desktop reported them, estimated from the text length
/// elsewhere (the average speaking rate of the known chunks).
class StreamTimeline {
  StreamTimeline(
    this.chunks,
    this.durationsS, {
    this.chapters = const [],
    double? charsPerSecond,
  }) : _starts = List<int>.filled(chunks.length + 1, 0),
       _known = List<bool>.filled(chunks.length, false) {
    var chars = 0, secs = 0.0;
    for (var i = 0; i < chunks.length; i++) {
      final d = i < durationsS.length ? durationsS[i] : null;
      if (d != null && d > 0) {
        chars += chunks[i].textLength;
        secs += d;
        _known[i] = true;
      }
    }
    this.charsPerSecond =
        charsPerSecond ??
        (secs > 0 && chars > 0 ? chars / secs : defaultCharsPerSecond);
    var t = 0;
    for (var i = 0; i < chunks.length; i++) {
      _starts[i] = t;
      final d = i < durationsS.length ? durationsS[i] : null;
      final s = _known[i] ? d! : chunks[i].textLength / this.charsPerSecond;
      t += (s * 1000).round().clamp(500, 1 << 30);
    }
    _starts[chunks.length] = t;
  }

  final List<StreamChunk> chunks;
  final List<double?> durationsS;

  /// The book's chapters (titles from the desktop's text.json); each chunk's
  /// `chapterId` says which one it belongs to. Empty until that is known.
  final List<BookChapter> chapters;
  final List<int> _starts;
  final List<bool> _known;
  late final double charsPerSecond;

  int get length => chunks.length;
  int get totalMs => _starts.last;
  int startMs(int i) => _starts[i.clamp(0, chunks.length)];
  int endMs(int i) => _starts[(i + 1).clamp(0, chunks.length)];

  /// Whether chunk [i]'s duration is real (synthesized) rather than estimated.
  bool isKnown(int i) => i >= 0 && i < _known.length && _known[i];

  /// Chunk and offset for a time on the virtual timeline (clamped).
  ChunkPosition locate(int ms) {
    if (chunks.isEmpty) return const ChunkPosition(0, 0);
    if (ms <= 0) return const ChunkPosition(0, 0);
    var lo = 0, hi = chunks.length - 1;
    while (lo < hi) {
      final mid = (lo + hi + 1) >> 1;
      if (_starts[mid] <= ms) {
        lo = mid;
      } else {
        hi = mid - 1;
      }
    }
    return ChunkPosition(lo, ms - _starts[lo]);
  }

  /// Chapters as the player's [TimelineChapter]s: each starts at its first
  /// chunk. Chapters with no chunks (Cover, Title Page) and untitled ones do
  /// not appear; an untitled run belongs to the chapter before it.
  List<TimelineChapter> timelineChapters() {
    if (chapters.isEmpty || chunks.isEmpty) return const [];
    final byId = {for (final c in chapters) c.id: c};
    final starts = <(String, int)>[];
    String? last;
    for (var i = 0; i < chunks.length; i++) {
      final id = chunks[i].chapterId;
      if (id == null || id == last) continue;
      last = id;
      final ch = byId[id];
      if (ch == null || !ch.hasContent || ch.title.isEmpty) continue;
      starts.add((ch.title, _starts[i]));
    }
    return [
      for (var i = 0; i < starts.length; i++)
        TimelineChapter(
          starts[i].$1,
          // The first chapter takes any untitled lead-in from time zero.
          i == 0 ? 0 : starts[i].$2,
          i + 1 < starts.length ? starts[i + 1].$2 : totalMs,
        ),
    ];
  }

  /// The timeline as the player's [Timeline], so position sync and the seek
  /// bar reuse the export code.
  Timeline toTimeline(String docId) => Timeline(
    exportId: 'stream-$docId',
    docId: docId,
    durationMs: totalMs,
    chapters: timelineChapters(),
    segments: [
      for (var i = 0; i < chunks.length; i++)
        TimelineSegment(
          chunks[i].id,
          chunks[i].firstSentenceId,
          _starts[i],
          _starts[i + 1],
          sentenceIds: chunks[i].sentenceIds,
        ),
    ],
  );
}

/// Where to start streaming: the desktop's reading position, or what follows
/// it when that part is skipped now (a footnote, say); the beginning without
/// one. (The offset is chunk-relative
/// seconds, as the desktop stores it, clamped into the chunk.)
///
/// The phone's own saved position ([localMs], saved at [localUpdatedAt]) wins
/// unless the desktop was active after it was saved; with no desktop position
/// (offline, or a doc built from the saved-parts manifest) it is used as is.
int streamStartMs(
  TimelineMap map,
  DocSummary? doc, {
  int? localMs,
  DateTime? localUpdatedAt,
}) {
  final sid = doc?.resumeSentenceId;
  final desktop = sid == null
      ? null
      : map.msForSentenceOrNext(sid, doc!.resumeOffsetS);
  final local = (localMs != null && localMs > 0) ? localMs : null;
  if (local == null) return desktop ?? 0;
  if (desktop == null) return local;
  final active = parseDesktopTime(doc!.lastActiveAt);
  if (active != null &&
      localUpdatedAt != null &&
      active.isAfter(localUpdatedAt)) {
    return desktop;
  }
  return local;
}

/// Chunk ids in `[from, from + ahead)` that are not known to be ready yet,
/// in playback order: what to POST to `synthesis/priority`.
List<String> chunksToPrioritize(
  List<StreamChunk> chunks,
  int from,
  Set<String> ready, {
  int ahead = kPriorityAhead,
}) {
  final out = <String>[];
  final start = from.clamp(0, chunks.length);
  final end = (start + ahead).clamp(0, chunks.length);
  for (var i = start; i < end; i++) {
    if (!ready.contains(chunks[i].id)) out.add(chunks[i].id);
  }
  return out;
}

/// Poll delay while a chunk is not ready: 1, 2, 3, then 5 s.
Duration pollDelay(int attempt) {
  const steps = [1, 2, 3, 5];
  return Duration(seconds: steps[attempt.clamp(0, steps.length - 1)]);
}

/// Why streaming playback is not producing sound right now.
enum StreamStatus {
  ok,
  waiting,
  offline,
  failed,
  notSaved,
  skippedUnsaved,

  /// The phone voice would read on but can't (the controller has the reason).
  phoneVoice,
}

/// Shown when playback reaches a part that is not saved on this phone and
/// the computer is out of reach.
const notSavedMessage =
    "The rest isn't on this phone yet — it continues when you're back near your computer.";

/// Shown for a few seconds after playback went past parts not saved on
/// this phone (the computer out of reach), so the jump isn't a mystery.
const skippedUnsavedMessage = "Skipped a part that isn't on this phone yet.";

/// The text for the player screen; null when all is well.
String? streamStatusMessage(StreamStatus s) {
  switch (s) {
    case StreamStatus.ok:
      return null;
    case StreamStatus.waiting:
      return 'Waiting for your computer…';
    case StreamStatus.offline:
      return 'Lost the connection to your computer. Playback resumes when it is back.';
    case StreamStatus.failed:
      return 'Your computer could not prepare what comes next yet. Retrying…';
    case StreamStatus.notSaved:
      return notSavedMessage;
    case StreamStatus.skippedUnsaved:
      return skippedUnsavedMessage;
    case StreamStatus.phoneVoice:
      return "The phone's voice can't read this book.";
  }
}

/// "23% ready on your computer" for the book screen.
String readyOnComputerText(double fraction) {
  final pct = (fraction.clamp(0.0, 1.0) * 100);
  final shown = pct >= 100
      ? 100
      : (pct > 0 && pct < 1)
      ? 1
      : pct.floor();
  return shown >= 100
      ? 'Fully ready on your computer'
      : '$shown% ready on your computer';
}
