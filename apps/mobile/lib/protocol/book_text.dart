// The book's structure from `GET /api/docs/{id}/text` (the desktop's
// text.json): chapters and the exact character range of every sentence. Only
// what the phone needs is kept (no block text), so the offline copy stays
// small. Pure Dart.

/// One chapter of the book. Chapters with no blocks (Cover, Title Page) have
/// nothing to read and are left out of chapter lists.
class BookChapter {
  const BookChapter({
    required this.id,
    required this.title,
    this.level = 1,
    this.hasContent = true,
  });
  final String id;
  final String title;
  final int level;
  final bool hasContent;
}

/// Character range of a sentence in the document's text (the same coordinate
/// space as a chunk's `char_start`).
class SentenceRange {
  const SentenceRange(this.start, this.end);
  final int start;
  final int end;
}

/// A picture of the book (an `image` block of text.json). Never read aloud;
/// the read-along view shows it in reading order, at [charStart].
class BookImage {
  const BookImage({
    required this.name,
    required this.charStart,
    this.alt = '',
    this.width = 0,
    this.height = 0,
  });

  /// File name served at `/api/docs/{id}/images/{name}` (content-hashed).
  final String name;
  final int charStart;
  final String alt;
  final int width, height;

  static final _safeName = RegExp(
    r'^[A-Za-z0-9_-]{1,128}\.(jpg|jpeg|png|gif|webp)$',
  );

  /// The image of a text.json block, or null when it is not a usable image
  /// (no path, or a file name the desktop proxy would refuse).
  static BookImage? fromBlock(Map b) {
    if (b['kind'] != 'image' || b['image_path'] is! String) return null;
    final path = b['image_path'] as String;
    final name = path.substring(path.lastIndexOf('/') + 1);
    if (!_safeName.hasMatch(name)) return null;
    return BookImage(
      name: name,
      charStart: (b['char_start'] as num?)?.toInt() ?? -1,
      alt: (b['alt'] as String?) ?? '',
      width: (b['width'] as num?)?.toInt() ?? 0,
      height: (b['height'] as num?)?.toInt() ?? 0,
    );
  }

  Map<String, dynamic> toJson() => {
    'name': name,
    'char_start': charStart,
    'alt': alt,
    'width': width,
    'height': height,
  };

  static BookImage? fromJson(Object? j) {
    if (j is! Map || j['name'] is! String) return null;
    return BookImage(
      name: j['name'] as String,
      charStart: (j['char_start'] as num?)?.toInt() ?? -1,
      alt: (j['alt'] as String?) ?? '',
      width: (j['width'] as num?)?.toInt() ?? 0,
      height: (j['height'] as num?)?.toInt() ?? 0,
    );
  }
}

/// Italic or bold text of the book, as a range in the document's text. The
/// desktop counts Unicode code points, as for sentences. [text] is what the
/// range covers: the view marks a place only when it reads the same there,
/// so a copy that no longer matches the shown text never marks the wrong
/// words.
class BookEmphasis {
  const BookEmphasis(this.start, this.end, this.text, {required this.bold});
  final int start, end;
  final String text;

  /// Bold, else italic. Text that is both has two ranges.
  final bool bold;

  /// The ranges of a text.json block (in block offsets there).
  static Iterable<BookEmphasis> fromBlock(Map b) sync* {
    final list = b['emphasis'];
    final at = b['char_start'], text = b['text'];
    if (list is! List || list.isEmpty || at is! num || text is! String) return;
    final runes = text.runes.toList();
    for (final e in list) {
      if (e is! Map || e['start'] is! num || e['end'] is! num) continue;
      final s = (e['start'] as num).toInt(), t = (e['end'] as num).toInt();
      final style = e['style'];
      if (s < 0 || t <= s || t > runes.length) continue;
      if (style != 'italic' && style != 'bold') continue;
      yield BookEmphasis(
        at.toInt() + s,
        at.toInt() + t,
        String.fromCharCodes(runes, s, t),
        bold: style == 'bold',
      );
    }
  }

  List<Object> toJson() => [start, end, bold ? 'b' : 'i', text];

  static BookEmphasis? fromJson(Object? j) => switch (j) {
    [final num s, final num e, final String style, final String text] =>
      BookEmphasis(s.toInt(), e.toInt(), text, bold: style == 'b'),
    _ => null,
  };
}

class BookText {
  const BookText({
    this.chapters = const [],
    this.sentences = const {},
    this.images = const [],
    this.emphasis = const [],
    this.hasImageInfo = true,
    this.version,
  });
  final List<BookChapter> chapters;

  /// The book's pictures in block (reading) order.
  final List<BookImage> images;

  /// Italic and bold text (EPUB and MOBI only).
  final List<BookEmphasis> emphasis;

  /// The [DocSummary.textVersion] this is a copy of; null when unknown (a
  /// copy from an older app). The loader refetches when the desktop's
  /// differs.
  final int? version;

  BookText withVersion(int? version) => BookText(
    chapters: chapters,
    sentences: sentences,
    images: images,
    emphasis: emphasis,
    hasImageInfo: hasImageInfo,
    version: version,
  );

  /// False for a copy saved before images were kept: the loader refetches it
  /// when the desktop is reachable.
  final bool hasImageInfo;

  /// Sentence id -> document-level character range.
  final Map<String, SentenceRange> sentences;

  bool get isEmpty => chapters.isEmpty && sentences.isEmpty;

  BookChapter? chapter(String? id) {
    if (id == null) return null;
    for (final c in chapters) {
      if (c.id == id) return c;
    }
    return null;
  }

  /// Parses the desktop's text.json.
  factory BookText.fromTextJson(Map<String, dynamic> j) {
    final chapters = <BookChapter>[
      for (final c in (j['chapters'] as List? ?? const []))
        if (c is Map && c['id'] is String)
          BookChapter(
            id: c['id'] as String,
            title: ((c['title'] as String?) ?? '').trim(),
            level: (c['level'] as num?)?.toInt() ?? 1,
            hasContent: ((c['block_ids'] as List?) ?? const []).isNotEmpty,
          ),
    ];
    final sentences = <String, SentenceRange>{};
    for (final b in (j['blocks'] as List? ?? const [])) {
      if (b is! Map) continue;
      for (final s in (b['sentences'] as List? ?? const [])) {
        if (s is Map &&
            s['id'] is String &&
            s['char_start'] is num &&
            s['char_end'] is num) {
          sentences[s['id'] as String] = SentenceRange(
            (s['char_start'] as num).toInt(),
            (s['char_end'] as num).toInt(),
          );
        }
      }
    }
    final images = <BookImage>[
      for (final b in (j['blocks'] as List? ?? const []))
        if (b is Map) ?BookImage.fromBlock(b),
    ];
    return BookText(
      chapters: chapters,
      sentences: sentences,
      images: images,
      emphasis: [
        for (final b in (j['blocks'] as List? ?? const []))
          if (b is Map) ...BookEmphasis.fromBlock(b),
      ],
    );
  }

  /// The slim form kept on disk.
  Map<String, dynamic> toJson() => {
    'chapters': [
      for (final c in chapters)
        {
          'id': c.id,
          'title': c.title,
          'level': c.level,
          'content': c.hasContent,
        },
    ],
    'sentences': {
      for (final e in sentences.entries) e.key: [e.value.start, e.value.end],
    },
    'images': [for (final i in images) i.toJson()],
    'emphasis': [for (final e in emphasis) e.toJson()],
    'version': ?version,
  };

  factory BookText.fromJson(Map<String, dynamic> j) => BookText(
    hasImageInfo: j['images'] is List,
    version: (j['version'] as num?)?.toInt(),
    emphasis: [
      for (final e in (j['emphasis'] as List? ?? const []))
        ?BookEmphasis.fromJson(e),
    ],
    images: [
      for (final i in (j['images'] as List? ?? const []))
        ?BookImage.fromJson(i),
    ],
    chapters: [
      for (final c in (j['chapters'] as List? ?? const []))
        BookChapter(
          id: c['id'] as String,
          title: (c['title'] as String?) ?? '',
          level: (c['level'] as num?)?.toInt() ?? 1,
          hasContent: c['content'] != false,
        ),
    ],
    sentences: {
      for (final e in ((j['sentences'] as Map?) ?? const {}).entries)
        e.key as String: SentenceRange(
          ((e.value as List)[0] as num).toInt(),
          ((e.value as List)[1] as num).toInt(),
        ),
    },
  );
}
