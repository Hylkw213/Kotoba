// Where a bookmark made "now" anchors in the book's text. Pure Dart.
import '../../protocol/text_models.dart';
import 'read_along.dart';
import 'timeline_map.dart';

/// The sentence a bookmark at playback time [ms] points at.
class BookmarkAnchor {
  const BookmarkAnchor({
    required this.sentenceId,
    required this.offsetS,
    this.quote = '',
  });
  final String sentenceId;

  /// Seconds into the sentence's chunk (the unit the desktop stores).
  final double offsetS;

  /// The sentence text when the read-along text is loaded, else ''.
  final String quote;
}

/// Anchors time [ms]: the sentence under it when the read-along [index] and
/// the chunk's [words] pin it down, else the chunk's first sentence (the
/// timeline only knows chunks). Null without a timeline.
BookmarkAnchor? anchorAt(
  TimelineMap? map,
  int ms, {
  ReadAlongIndex? index,
  List<ChunkWord>? words,
}) {
  final hit = map?.locate(ms);
  if (hit == null) return null;
  final offsetS = hit.offsetMs / 1000;
  final seg = hit.segment;
  final point = index?.locate(map, ms, words: words);
  if (point != null) {
    final e = index!.entries[point.entry];
    final ids = e.chunk.sentenceIds;
    // Sentence spans and ids line up one to one when the desktop's exact
    // ranges were used; otherwise stay at the chunk's first sentence.
    if (e.sentences.length == ids.length && point.sentence < ids.length) {
      final span = e.sentences[point.sentence];
      return BookmarkAnchor(
        sentenceId: ids[point.sentence],
        offsetS: offsetS,
        quote: e.chunk.text.substring(span.start, span.end),
      );
    }
    final first = e.sentences.isEmpty ? null : e.sentences.first;
    return BookmarkAnchor(
      sentenceId: seg.sentenceId,
      offsetS: offsetS,
      quote: ids.length <= 1 && first != null
          ? e.chunk.text.substring(first.start, first.end)
          : '',
    );
  }
  return BookmarkAnchor(sentenceId: seg.sentenceId, offsetS: offsetS);
}
