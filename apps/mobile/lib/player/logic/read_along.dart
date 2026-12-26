// Position -> text mapping for the read-along view. Pure Dart.
import '../../protocol/book_text.dart';
import '../../protocol/code_points.dart';
import '../../protocol/models.dart';
import '../../protocol/text_models.dart';
import 'timeline_map.dart';

/// Half-open character range `[start, end)` of one sentence in a chunk.
class SentenceSpan {
  const SentenceSpan(this.start, this.end);
  final int start;
  final int end;
  @override
  String toString() => 'SentenceSpan($start, $end)';
}

final _sentenceEnd = RegExp(
  r'''[.!?\u2026]+["\u201d\u2019\x27)\]]*(?=\s)|\n+''',
);

/// Splits [text] into sentences (whitespace trimmed off the ends). The api
/// gives no per-sentence offsets in the chunk list, so this is a plain
/// heuristic: only the fallback when the book's text.json (exact ranges, see
/// [exactSpans]) is not available. Highlighting and tap targets use it.
List<SentenceSpan> splitSentences(String text) {
  final out = <SentenceSpan>[];
  void add(int a, int b) {
    while (a < b && text.codeUnitAt(a) <= 0x20) {
      a++;
    }
    while (b > a && text.codeUnitAt(b - 1) <= 0x20) {
      b--;
    }
    if (b > a) out.add(SentenceSpan(a, b));
  }

  var from = 0;
  for (final m in _sentenceEnd.allMatches(text)) {
    add(from, m.end);
    from = m.end;
  }
  add(from, text.length);
  return out;
}

/// The desktop's own sentence boundaries for [c], as ranges into its text:
/// each of the chunk's sentence ids looked up in [book], shifted to chunk
/// coordinates and clamped (a long sentence can span several chunks). Null
/// when anything is missing or out of range, so the caller falls back to
/// [splitSentences].
List<SentenceSpan>? exactSpans(TextChunk c, BookText? book) {
  if (book == null || c.charStart < 0 || c.sentenceIds.isEmpty) return null;
  // The ranges count code points, the string UTF-16 units.
  final cp = CodePoints.forChunk(c);
  final out = <SentenceSpan>[];
  for (final id in c.sentenceIds) {
    final r = book.sentences[id];
    if (r == null) return null;
    var a = cp.unit(r.start - c.charStart), b = cp.unit(r.end - c.charStart);
    if (b <= a) continue;
    while (a < b && c.text.codeUnitAt(a) <= 0x20) {
      a++;
    }
    while (b > a && c.text.codeUnitAt(b - 1) <= 0x20) {
      b--;
    }
    if (b > a) out.add(SentenceSpan(a, b));
  }
  if (out.isEmpty) return null;
  out.sort((x, y) => x.start.compareTo(y.start));
  for (var i = 1; i < out.length; i++) {
    if (out[i].start < out[i - 1].end) return null; // overlap: not trustworthy
  }
  return out;
}

/// Part of a chunk's text that is italic, bold or both.
class StyledSpan {
  const StyledSpan(
    this.start,
    this.end, {
    this.italic = false,
    this.bold = false,
  });
  final int start;
  final int end;
  final bool italic, bold;
  @override
  String toString() =>
      'StyledSpan($start, $end${italic ? ', italic' : ''}${bold ? ', bold' : ''})';
}

/// The parts of [c] that [ranges] mark, in order and without overlap, as
/// offsets into its text. A range can start or end in another chunk; one
/// whose text is not what the chunk says there is left out.
List<StyledSpan> styledSpans(TextChunk c, Iterable<BookEmphasis> ranges) {
  if (c.charStart < 0 || ranges.isEmpty) return const [];
  final text = c.text;
  // The ranges count code points, the string UTF-16 units.
  final cp = CodePoints.forChunk(c);
  final len = cp.length;
  final unit = cp.unit;
  String plain(String s) => s.replaceAll(_space, ' ');
  final hits = <(int, int, bool)>[];
  final cuts = <int>{};
  for (final r in ranges) {
    final from = r.start - c.charStart, to = r.end - c.charStart;
    final a = from < 0 ? 0 : from, b = to > len ? len : to;
    if (a >= b) continue;
    final s = unit(a), e = unit(b);
    final here = String.fromCharCodes(r.text.runes.skip(a - from).take(b - a));
    if (plain(here) != plain(text.substring(s, e))) continue;
    hits.add((s, e, r.bold));
    cuts
      ..add(s)
      ..add(e);
  }
  final at = cuts.toList()..sort();
  final out = <StyledSpan>[];
  for (var i = 0; i + 1 < at.length; i++) {
    final s = at[i], e = at[i + 1];
    final on = hits.where((h) => h.$1 <= s && h.$2 >= e);
    if (on.isEmpty) continue;
    out.add(
      StyledSpan(s, e, italic: on.any((h) => !h.$3), bold: on.any((h) => h.$3)),
    );
  }
  return out;
}

final _space = RegExp(r'\s');

/// One shown block of text: a chunk plus its sentence spans.
class ReadEntry {
  ReadEntry(this.chunk, {BookText? book})
    : sentences = exactSpans(chunk, book) ?? splitSentences(chunk.text),
      codePoints = CodePoints.forChunk(chunk);
  final TextChunk chunk;

  /// Word timings count code points into [chunk]'s text; this makes them
  /// string indexes, as [sentences] are.
  final CodePoints codePoints;
  final List<SentenceSpan> sentences;

  /// The italic and bold parts of the text.
  List<StyledSpan> styles = const [];

  /// Pictures shown above this text (they sit between the previous entry and
  /// this one in the book). Display only: they have no time in the audio.
  List<BookImage> imagesBefore = const [];
  String get id => chunk.id;

  /// The id of sentence [i] of [sentences]; null when the two don't line up
  /// (the text was split here, not by the desktop).
  String? sentenceId(int i) =>
      sentences.length == chunk.sentenceIds.length &&
          i >= 0 &&
          i < sentences.length
      ? chunk.sentenceIds[i]
      : null;

  /// Index into [sentences] of the desktop's sentence [id]; null when unknown.
  int? indexOfSentence(String id) {
    if (sentences.length != chunk.sentenceIds.length) return null;
    final i = chunk.sentenceIds.indexOf(id);
    return i < 0 ? null : i;
  }
}

/// Where playback is in the text.
class ReadPoint {
  const ReadPoint(this.entry, this.sentence, this.word);

  /// Index into [ReadAlongIndex.entries].
  final int entry;
  final int sentence;

  /// Character range of the spoken word, null without word timings.
  final ({int start, int end})? word;
}

/// The chunks shown in the text view, in reading order, with lookups between
/// playback time and text.
class ReadAlongIndex {
  /// With [onlyIds] only those chunks are shown (an export leaves out the
  /// chunks the user skipped, so the text matches what is heard). Without it,
  /// chunks the desktop skips (front matter etc.) are left out too.
  ReadAlongIndex(List<TextChunk> chunks, {Set<String>? onlyIds, BookText? book})
    : entries = [
        for (final c in [...chunks]..sort((a, b) => a.index.compareTo(b.index)))
          if (c.text.trim().isNotEmpty &&
              (onlyIds != null ? onlyIds.contains(c.id) : !c.skipped))
            ReadEntry(c, book: book),
      ] {
    for (var i = 0; i < entries.length; i++) {
      _byId[entries[i].id] = i;
    }
    _placeImages(book?.images ?? const []);
    _placeEmphasis(book?.emphasis ?? const []);
  }

  void _placeEmphasis(List<BookEmphasis> all) {
    if (all.isEmpty) return;
    final ranges = [...all]..sort((a, b) => a.start.compareTo(b.start));
    final byStart = [
      for (final e in entries)
        if (e.chunk.charStart >= 0) e,
    ]..sort((a, b) => a.chunk.charStart.compareTo(b.chunk.charStart));
    // Both run in text order; a range stays in [open] until the text is past
    // it, as it can cover several chunks.
    var open = <BookEmphasis>[];
    var next = 0;
    for (final e in byStart) {
      final from = e.chunk.charStart, to = from + e.chunk.text.length;
      while (next < ranges.length && ranges[next].start < to) {
        open.add(ranges[next++]);
      }
      open = [
        for (final r in open)
          if (r.end > from) r,
      ];
      if (open.isNotEmpty) e.styles = styledSpans(e.chunk, open);
    }
  }

  /// Pictures after the last entry.
  List<BookImage> trailingImages = const [];

  /// Puts each picture above the first entry that starts at or after its
  /// position in the text (block order is kept for pictures at the same
  /// spot); past the last entry they trail. A picture with no position is
  /// left out. Entries without a known start (an old saved copy) are passed
  /// over, so such a book shows its pictures at the end.
  void _placeImages(List<BookImage> images) {
    final before = <int, List<BookImage>>{};
    final trailing = <BookImage>[];
    for (final img in images) {
      if (img.charStart < 0) continue;
      var at = -1;
      for (var i = 0; i < entries.length; i++) {
        final s = entries[i].chunk.charStart;
        if (s >= img.charStart) {
          at = i;
          break;
        }
      }
      if (at < 0) {
        trailing.add(img);
      } else {
        (before[at] ??= []).add(img);
      }
    }
    for (final e in before.entries) {
      entries[e.key].imagesBefore = e.value;
    }
    trailingImages = trailing;
  }

  final List<ReadEntry> entries;
  final _byId = <String, int>{};

  int? entryOf(String chunkId) => _byId[chunkId];

  /// The text under playback time [ms]; null without a timeline or when the
  /// chunk playing has no text.
  ReadPoint? locate(TimelineMap? map, int ms, {List<ChunkWord>? words}) {
    final hit = map?.locate(ms);
    if (hit == null) return null;
    final i = _byId[hit.segment.chunkId];
    if (i == null) return null;
    final e = entries[i];
    if (e.sentences.isEmpty) return null;
    final len = hit.segment.endMs - hit.segment.startMs;
    int char;
    ({int start, int end})? word;
    if (words != null && words.isNotEmpty) {
      var w = 0;
      for (var k = 0; k < words.length; k++) {
        if (words[k].startS * 1000 <= hit.offsetMs) w = k;
      }
      final cp = e.codePoints;
      char = cp.unit(words[w].charStart);
      word = words[w].sentence
          ? null
          : (start: char, end: cp.unit(words[w].charEnd));
    } else {
      final f = len <= 0 ? 0.0 : (hit.offsetMs / len).clamp(0.0, 1.0);
      char = (f * e.chunk.text.length).floor();
    }
    return ReadPoint(i, sentenceAt(e.sentences, char), word);
  }

  /// Playback time that starts sentence [sentence] of entry [entry]: from the
  /// word timings when known, else proportional to the characters before it.
  /// Null when the chunk is not in the timeline. [at]: from the word at this
  /// place in the entry's text instead.
  int? seekMs(
    TimelineMap? map,
    int entry,
    int sentence, {
    List<ChunkWord>? words,
    int? at,
  }) {
    if (map == null || entry < 0 || entry >= entries.length) return null;
    final e = entries[entry];
    if (sentence < 0 || sentence >= e.sentences.length) return null;
    TimelineSegment? seg;
    for (final s in map.segments) {
      if (s.chunkId == e.id) {
        seg = s;
        break;
      }
    }
    if (seg == null) return null;
    final len = seg.endMs - seg.startMs;
    final start = at ?? e.sentences[sentence].start;
    if ((at == null && sentence == 0) || start <= 0) return seg.startMs;
    if (words != null) {
      for (final w in words) {
        final cp = e.codePoints;
        if (cp.unit(w.charStart) >= start ||
            (at != null && !w.sentence && cp.unit(w.charEnd) > at)) {
          return seg.startMs + (w.startS * 1000).round().clamp(0, len);
        }
      }
    }
    final f = (start / e.chunk.text.length).clamp(0.0, 1.0);
    return seg.startMs + (f * len).round();
  }
}

/// Index of the sentence containing character [char] (the last one starting
/// at or before it).
int sentenceAt(List<SentenceSpan> s, int char) {
  var idx = 0;
  for (var i = 0; i < s.length; i++) {
    if (s[i].start <= char) idx = i;
  }
  return idx;
}

/// Entry indexes whose word timings to hold: the one playing and [ahead]
/// following, so the highlight never waits on a fetch at a chunk boundary.
List<int> wordWindow(int current, int total, {int ahead = 1}) => [
  for (var i = current; i <= current + ahead && i < total; i++)
    if (i >= 0) i,
];
