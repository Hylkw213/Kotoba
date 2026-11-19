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

class BookText {
  const BookText({
    this.chapters = const [],
    this.sentences = const {},
    this.images = const [],
    this.hasImageInfo = true,
  });
  final List<BookChapter> chapters;

  /// The book's pictures in block (reading) order.
  final List<BookImage> images;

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
    return BookText(chapters: chapters, sentences: sentences, images: images);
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
  };

  factory BookText.fromJson(Map<String, dynamic> j) => BookText(
    hasImageInfo: j['images'] is List,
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
