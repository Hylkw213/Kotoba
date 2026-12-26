// Book text for the read-along view. Pure Dart.

/// One chunk of the book's text (a few sentences), from
/// `GET /api/docs/{id}/chunks`. Only what the phone needs is kept, so the
/// offline cache stays small.
class TextChunk {
  const TextChunk({
    required this.id,
    required this.index,
    required this.text,
    this.sentenceIds = const [],
    this.isHeading = false,
    this.chapterId,
    this.charStart = -1,
    this.charEnd = -1,
    this.skipped = false,
  });
  final String id;
  final int index;
  final String text;
  final List<String> sentenceIds;
  final bool isHeading;
  final String? chapterId;

  /// The chunk's range in the document text (-1 when unknown, e.g. a copy
  /// saved by an older version); sentence ranges are in the same space.
  final int charStart;
  final int charEnd;

  /// The desktop's skip rule applied to this chunk's block (front matter,
  /// captions, ... per the book's settings); such chunks are not read aloud.
  final bool skipped;

  factory TextChunk.fromJson(Map<String, dynamic> j) => TextChunk(
    id: j['id'] as String,
    index: (j['index'] as num?)?.toInt() ?? 0,
    text: (j['text'] as String?) ?? '',
    sentenceIds: [
      for (final id in (j['sentence_ids'] as List? ?? const []))
        if (id is String) id,
    ],
    isHeading: j['is_heading'] == true,
    chapterId: j['chapter_id'] as String?,
    charStart: (j['char_start'] as num?)?.toInt() ?? -1,
    charEnd: (j['char_end'] as num?)?.toInt() ?? -1,
    skipped: j['skipped'] == true,
  );

  Map<String, dynamic> toJson() => {
    'id': id,
    'index': index,
    'text': text,
    'sentence_ids': sentenceIds,
    'is_heading': isHeading,
    'chapter_id': chapterId,
    'char_start': charStart,
    'char_end': charEnd,
    'skipped': skipped,
  };
}

/// One spoken word of a chunk, from `GET .../audio/{chunk}.json`. Times are
/// seconds from the chunk's start at base speed; char offsets are into the
/// chunk's text.
class ChunkWord {
  const ChunkWord(
    this.startS,
    this.endS,
    this.charStart,
    this.charEnd, {
    this.sentence = false,
    this.exact = false,
    this.stop,
    this.quiet,
  });

  /// The times come from the sound itself, not from the length of the text.
  final bool exact;

  /// Where to stop after it without cutting a sound, and how long the voice
  /// is silent there (seconds; only when asked for, for learners).
  final double? stop, quiet;

  /// Stands for a whole sentence: a phone voice that doesn't say where its
  /// words are.
  final bool sentence;
  final double startS;
  final double endS;
  final int charStart;
  final int charEnd;

  static List<ChunkWord> listFromJson(Map<String, dynamic> j) => [
    for (final w in (j['words'] as List? ?? const []))
      if (w is Map && w['char_start'] is num && w['char_end'] is num)
        ChunkWord(
          (w['s'] as num?)?.toDouble() ?? 0,
          (w['e'] as num?)?.toDouble() ?? 0,
          (w['char_start'] as num).toInt(),
          (w['char_end'] as num).toInt(),
          exact: const {'native', 'aligned'}.contains(j['timing_source']),
          stop: (w['stop'] as num?)?.toDouble(),
          quiet: (w['quiet'] as num?)?.toDouble(),
        ),
  ];
}
