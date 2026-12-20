// The chapter list of "Save some chapters": which chapters a file can have,
// and what the choice is called. Pure Dart. Follows the desktop's export
// dialog (apps/web/src/lib/exportChapters.ts) and the api's rules
// (`resolve_chapters` in apps/api/app/services/export.py).
import '../player/logic/stream_plan.dart';
import '../protocol/book_text.dart';
import '../protocol/models.dart';

class ExportChapter {
  const ExportChapter({
    required this.id,
    required this.title,
    required this.position,
    required this.ms,
    required this.missingMs,
  });
  final String id;
  final String title;

  /// 1-based, counting only the chapters listed here, as in the file's name.
  final int position;

  /// Length at normal speed: real where the audio exists, else estimated.
  final int ms;

  /// The part of [ms] the computer still has to make.
  final int missingMs;
}

/// The chapters with something to read, in book order: nothing before the
/// start of the book's real content, and no skipped text. [durations] are
/// indexed like [chunks] (null: not made yet).
List<ExportChapter> exportChapters({
  required List<BookChapter> chapters,
  required List<StreamChunk> chunks,
  List<double?> durations = const [],
  String? startChapterId,
  String? startSentenceId,
}) {
  final startAt = startChapterId == null
      ? 0
      : chapters.indexWhere((c) => c.id == startChapterId);
  final first = startSentenceId == null
      ? -1
      : chunks.indexWhere(
          (c) =>
              c.chapterId == startChapterId &&
              c.sentenceIds.contains(startSentenceId),
        );
  final line = StreamTimeline(chunks, durations);
  final ms = <String, int>{}, missing = <String, int>{};
  for (var i = 0; i < chunks.length; i++) {
    final c = chunks[i], id = c.chapterId;
    if (id == null || c.skipped) continue;
    if (id == startChapterId && i < first) continue;
    final len = line.endMs(i) - line.startMs(i);
    ms[id] = (ms[id] ?? 0) + len;
    if (!line.isKnown(i)) missing[id] = (missing[id] ?? 0) + len;
  }
  final out = <ExportChapter>[];
  for (var i = startAt < 0 ? 0 : startAt; i < chapters.length; i++) {
    final c = chapters[i], len = ms[c.id];
    if (len == null) continue;
    out.add(
      ExportChapter(
        id: c.id,
        title: c.title.isEmpty ? 'Untitled' : c.title,
        position: out.length + 1,
        ms: len,
        missingMs: missing[c.id] ?? 0,
      ),
    );
  }
  return out;
}

/// `[3, 4]` -> "Chapters 3-4", `[1, 3, 4, 5]` -> "Chapters 1, 3-5", from
/// ascending [positions]; "12 chapters" when that gets long. The same words
/// as the computer's (`chapters_label` in export.py).
String chaptersLabel(List<int> positions) {
  final runs = <(int, int)>[];
  for (final p in positions) {
    if (runs.isNotEmpty && p == runs.last.$2 + 1) {
      runs.last = (runs.last.$1, p);
    } else {
      runs.add((p, p));
    }
  }
  final parts = [for (final (a, b) in runs) a == b ? '$a' : '$a-$b'].join(', ');
  final label = positions.length == 1 ? 'Chapter $parts' : 'Chapters $parts';
  return label.length <= 60 ? label : '${positions.length} chapters';
}
