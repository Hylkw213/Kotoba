import 'dart:convert';
import 'dart:math' as math;
import 'dart:typed_data';

import 'package:html/dom.dart' as dom;

import '../protocol/book_text.dart';
import '../protocol/code_points.dart';
import '../protocol/text_models.dart';
import 'epub_package.dart';
import 'hidden_styles.dart';
import 'sentences.dart';
import 'zip_file.dart';

/// A book's text in the shape the player works with.
class EpubText {
  const EpubText(this.chunks, this.book, this.words);
  final List<TextChunk> chunks;
  final BookText book;
  final int words;

  /// The number of the last sentence that is read aloud.
  int get lastRead => int.parse(
    chunks.lastWhere((c) => !c.skipped).sentenceIds.last.split(':s').last,
  );
}

/// A paragraph or heading of a book, as read from its file (EPUB or PDF).
class TextBlock {
  TextBlock(this.text, this.heading, this.skipped, this.styles);
  final String text;

  /// 1-6, or 0 for anything but a heading.
  final int heading;
  bool skipped;
  final List<(int, int, bool)> styles; // start, end, bold
  int start = 0; // in the book's text, in code points (as the desktop)
}

class _Picture {
  _Picture(this.block, this.image);
  final int block; // shown above this one
  final BookImage image;
}

/// How long a part gets, as on the desktop.
const _maxChunk = 300;

/// Reads the text of [book]. [saveImage] keeps a picture and says under which
/// name and size (null: not worth showing); [onProgress] gets 0 to 1.
EpubText readEpubText(
  EpubPackage book, {
  required ({String name, int width, int height})? Function(
    EpubItem item,
    Uint8List bytes,
  )
  saveImage,
  void Function(double)? onProgress,
}) {
  final r = _Reader(book, saveImage);
  for (var i = 0; i < book.spine.length; i++) {
    r.readFile(book.spine[i]);
    onProgress?.call((i + 1) / book.spine.length);
  }
  return r.finish();
}

const _blocks = {
  'address', 'article', 'aside', 'blockquote', 'body', 'caption', 'center', //
  'dd', 'details', 'div', 'dl', 'dt', 'fieldset', 'figcaption', 'figure',
  'footer', 'form', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'header', 'hgroup',
  'hr', 'li', 'main', 'ol', 'p', 'pre', 'section', 'table', 'tbody', 'tfoot',
  'thead', 'tr', 'ul',
};

/// Never read or shown. `rt` and `rp`: the reading beside Japanese text,
/// which would be spoken twice.
const _dropped = {
  'head', 'script', 'style', 'template', 'nav', 'rt', 'rp', 'audio', //
  'video', 'object', 'iframe', 'math',
};

const _notes = {
  'footnote',
  'footnotes',
  'endnote',
  'endnotes',
  'rearnote',
  'rearnotes',
  'note',
};
const _frontMatter = {
  'titlepage', 'halftitlepage', 'copyright-page', 'dedication', 'colophon', //
  'imprint', 'acknowledgments', 'toc', 'landmarks', 'loi', 'lot',
};

class _Reader {
  _Reader(this.book, this.saveImage);
  final EpubPackage book;
  final ({String name, int width, int height})? Function(EpubItem, Uint8List)
  saveImage;

  final blocks = <TextBlock>[];
  final pictures = <_Picture>[];

  /// The block each file, and each named place in one, starts at.
  final places = <String, int>{};
  final _savedImages = <String, ({String name, int width, int height})?>{};
  int _textBytes = 0;
  static const _maxText = 64 << 20;

  late String _path;
  final _buf = StringBuffer();
  final _marks = <(int, int, bool)>[];

  void readFile(EpubItem item) {
    places[item.path] = blocks.length;
    final raw = book.zip.read(item.path, limit: 16 << 20);
    if (raw == null || raw.isEmpty) return;
    _textBytes += raw.length;
    if (_textBytes > _maxText) throw EpubProblem.tooBig;
    _path = item.path;
    final page = parseContent(raw);
    final body = page.body;
    if (body == null) return;
    _styles(page).mark(body);
    _walk(body, 0, false, 0);
    _flush(0, false);
  }

  final _css = <String, String>{};
  final _sheets = <String, HiddenStyles>{};

  /// What the stylesheets of [page] hide. A book's pages nearly always have
  /// the same ones, so each set is read once.
  HiddenStyles _styles(dom.Document page) {
    final sources = <String>[];
    for (final e in page.querySelectorAll('link, style')) {
      if (e.localName == 'style') {
        sources.add(e.text);
      } else if ((e.attributes['rel'] ?? '').toLowerCase().contains(
        'stylesheet',
      )) {
        final to = resolveHref(_path, e.attributes['href'] ?? '');
        if (to != null) sources.add(_css[to.$1] ??= _readCss(to.$1));
      }
    }
    return _sheets[sources.join('\n')] ??= HiddenStyles(sources);
  }

  String _readCss(String path) {
    try {
      return utf8.decode(
        book.zip.read(path, limit: 4 << 20) ?? const [],
        allowMalformed: true,
      );
    } on EpubProblem {
      return ''; // the book is fine without it
    }
  }

  void _walk(dom.Element e, int heading, bool skipped, int depth) {
    if (depth > 400) return;
    final tag = e.localName ?? '';
    if (e.id.isNotEmpty) _place(e.id);
    if (tag == 'a' && e.attributes['name'] != null) {
      _place(e.attributes['name']!);
    }
    if (_dropped.contains(tag) || _isHidden(e)) return;
    if (tag == 'br') return _buf.write(' ');
    if (tag == 'img' || tag == 'image') return _picture(e);
    if (_isNoteRef(e)) return;

    final block = _blocks.contains(tag);
    if (!block) {
      final bold = switch (tag) {
        'b' || 'strong' => true,
        'i' || 'em' || 'cite' || 'dfn' => false,
        _ => null,
      };
      final from = _buf.length;
      _children(e, heading, skipped, depth);
      if (bold != null && _buf.length > from) {
        _marks.add((from, _buf.length, bold));
      }
      return;
    }
    _flush(heading, skipped);
    final types = epubTypes(e);
    final h = tag.length == 2 && tag[0] == 'h' ? int.tryParse(tag[1]) : null;
    heading = h ?? heading;
    skipped =
        skipped ||
        types.any(_notes.contains) ||
        types.any(_frontMatter.contains) ||
        e.classes.contains('pg-boilerplate'); // Project Gutenberg's license
    if (!skipped && _isContents(e)) {
      skipped = true;
      // Its "Contents" above it too.
      final above = blocks.lastOrNull;
      if (above != null && above.heading > 0 && above.text.length < 30) {
        above.skipped = true;
      }
    }
    _children(e, heading, skipped, depth);
    _flush(heading, skipped);
  }

  static final _hiddenStyle = RegExp(
    r'(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\b',
    caseSensitive: false,
  );
  static final _headingTag = RegExp(r'^h[1-6]$');

  /// Not shown by a reading app. By the desktop's rules, a heading stays, as
  /// a book may hide the title of a chapter that has it as a picture; so does
  /// a note.
  static bool _isHidden(dom.Element e) {
    if (!e.attributes.containsKey('hidden') &&
        !_hiddenStyle.hasMatch(e.attributes['style'] ?? '')) {
      return false;
    }
    return !epubTypes(e).any(_notes.contains) &&
        ![
          e,
          ...e.getElementsByTagName('*'),
        ].any((d) => _headingTag.hasMatch(d.localName ?? ''));
  }

  void _children(dom.Element e, int heading, bool skipped, int depth) {
    for (final n in e.nodes) {
      if (n is dom.Text) {
        _buf.write(n.data);
      } else if (n is dom.Element) {
        if (n.localName == 'td' || n.localName == 'th') _buf.write(' ');
        _walk(n, heading, skipped, depth + 1);
      }
    }
  }

  void _place(String name) =>
      places.putIfAbsent('$_path#$name', () => blocks.length);

  /// A printed table of contents: a list or table of links into the book.
  bool _isContents(dom.Element e) {
    final tag = e.localName;
    if (tag != 'table' && tag != 'ul' && tag != 'ol') return false;
    final links = [
      for (final a in e.getElementsByTagName('a'))
        if (a.attributes['href'] case final String to
            when to.contains('#') || to.contains('html'))
          a,
    ];
    if (links.length < 4) return false;
    // "Chapter I" may be the link, with the title beside it.
    final around = Set<dom.Node>.identity();
    for (final a in links) {
      for (dom.Node? n = a; n != null && !identical(n, e); n = n.parentNode) {
        if (!around.add(n)) break;
      }
    }
    if (e.getElementsByTagName(tag == 'table' ? 'tr' : 'li').every((r) {
      final text = r.text.trim();
      return text.isEmpty || (text.length < 150 && around.contains(r));
    })) {
      return true;
    }
    int letters(String s) => s.replaceAll(_space, '').length;
    final linked = links.fold(0, (n, a) => n + letters(a.text));
    return linked > 0.6 * letters(e.text);
  }

  static final _marker = RegExp(
    r'^[\[(]?\s*(?:\d{1,3}|[*†‡§]+|[a-z]|[ivxlc]{1,4})\s*[\])]?$',
    caseSensitive: false,
  );
  static final _noteName = RegExp(
    r'note|fn|ref|cite|endn',
    caseSensitive: false,
  );
  static final _noteClass = RegExp(
    r'(?:^|[\s_-])(?:note\w*|\w*ref|fn\w*|sup\w*)(?:$|[\s_-])',
    caseSensitive: false,
  );

  /// A footnote's marker in the text ("[12]"), by the desktop's rules: marked
  /// as one, or a short link that looks like one.
  static bool _isNoteRef(dom.Element e) {
    final tag = e.localName;
    if (tag != 'a' && tag != 'sup' && tag != 'span') return false;
    if (epubTypes(e).contains('noteref')) return true;
    if (tag == 'span') return false;
    bool linked(dom.Element? a) =>
        a?.localName == 'a' && (a!.attributes['href'] ?? '').contains('#');
    final text = e.text.trim();
    if (!_marker.hasMatch(text)) return false;
    if (tag == 'sup') {
      return e.getElementsByTagName('a').any(linked) || linked(e.parent);
    }
    if (!linked(e)) return false;
    final to = e.attributes['href']!;
    return e.getElementsByTagName('sup').isNotEmpty ||
        !text.contains(RegExp(r'[A-Za-z0-9]')) ||
        _noteName.hasMatch(to.substring(to.indexOf('#') + 1)) ||
        [
          e,
          ...e.getElementsByTagName('*'),
        ].any((d) => _noteClass.hasMatch(d.className));
  }

  void _picture(dom.Element e) {
    String? href = e.attributes['src'];
    if (e.localName == 'image' || href == null) {
      for (final a in e.attributes.entries) {
        if ('${a.key}'.endsWith('href')) href = a.value;
      }
    }
    final to = resolveHref(_path, href ?? '');
    final item = to == null ? null : book.item(to.$1);
    if (item == null || item.properties.contains('cover-image')) return;
    final saved = _savedImages.putIfAbsent(item.path, () {
      try {
        final bytes = book.zip.read(item.path);
        return bytes == null ? null : saveImage(item, bytes);
      } on EpubProblem {
        return null; // the book is fine without it
      }
    });
    if (saved == null) return;
    pictures.add(
      _Picture(
        blocks.length,
        BookImage(
          name: saved.name,
          charStart: 0,
          alt: (e.attributes['alt'] ?? '').replaceAll(_space, ' ').trim(),
          width: saved.width,
          height: saved.height,
        ),
      ),
    );
  }

  static final _space = RegExp(r'\s+');
  static bool _isSpace(int c) =>
      c <= 0x20 || c == 0xA0 || c == 0x2028 || c == 0x2029 || c == 0xFEFF;

  /// Ends the paragraph being read: single spaces, soft hyphens out.
  void _flush(int heading, bool skipped) {
    if (_buf.isEmpty) return;
    final raw = _buf.toString();
    _buf.clear();
    final out = StringBuffer();
    final at = _marks.isEmpty ? null : List.filled(raw.length + 1, 0);
    var gap = false;
    for (var i = 0; i < raw.length; i++) {
      final c = raw.codeUnitAt(i);
      if (_isSpace(c)) {
        gap = out.isNotEmpty;
        at?[i] = out.length + (gap ? 1 : 0);
        continue;
      }
      if (c == 0xAD || c == 0x200B) {
        at?[i] = out.length;
        continue;
      }
      if (gap) out.write(' ');
      gap = false;
      at?[i] = out.length;
      out.writeCharCode(c);
    }
    at?[raw.length] = out.length;
    final marks = [..._marks];
    _marks.clear();
    if (out.isEmpty) return;
    final text = out.toString();
    final styles = <(int, int, bool)>[];
    if (at != null) {
      for (final (a, b, bold) in marks) {
        var end = math.min(at[b], text.length);
        if (end > at[a] && text.codeUnitAt(end - 1) == 0x20) end--;
        if (end > at[a] && !(bold && heading > 0)) {
          styles.add((at[a], end, bold));
        }
      }
    }
    blocks.add(TextBlock(text, heading, skipped, styles));
  }

  // ---- the book ----------------------------------------------------------

  EpubText finish() {
    if (blocks.isEmpty) throw EpubProblem.noText;
    return buildBookText(
      blocks,
      _chapters(),
      language: book.language,
      pictures: [for (final p in pictures) (p.block, p.image)],
    );
  }

  /// Title, level and first block of each chapter: the book's contents, else
  /// its headings, else one.
  List<(String, int, int)> _chapters() {
    var out = <(String, int, int)>[];
    for (final t in book.toc) {
      final at =
          (t.fragment == null ? null : places['${t.path}#${t.fragment}']) ??
          places[t.path];
      if (at == null || at >= blocks.length) continue;
      // Out of order (a note's own list, say): can't be a chapter here.
      if (out.isNotEmpty && at < out.last.$3) continue;
      out.add((t.title, t.level, at));
    }
    if (out.isEmpty) {
      for (final level in [1, 2, 3]) {
        out = [
          for (var i = 0; i < blocks.length; i++)
            if (blocks[i].heading case final h when h > 0 && h <= level)
              if (!blocks[i].skipped) (blocks[i].text, h, i),
        ];
        if (out.length > 1) break;
      }
    }
    if (out.isEmpty || out.first.$3 > 0) {
      out.insert(0, (book.title.isEmpty ? 'Beginning' : book.title, 1, 0));
    }
    return out;
  }
}

/// The book [blocks] make: its text, sentences and parts as the desktop keeps
/// them. [chapters] are title, level and first block; [pictures] are shown
/// above their block.
EpubText buildBookText(
  List<TextBlock> blocks,
  List<(String, int, int)> chapters, {
  String? language,
  List<(int, BookImage)> pictures = const [],
}) {
  if (blocks.isEmpty) throw EpubProblem.noText;
  // A book marked as nothing but front matter: read it all the same.
  final all = blocks.every((b) => b.skipped);
  final text = StringBuffer();
  final sentences = <String, SentenceRange>{};
  final emphasis = <BookEmphasis>[];
  final chunks = <TextChunk>[];
  final read = <int>{};
  var words = 0, chapter = 0, points = 0;
  for (var i = 0; i < blocks.length; i++) {
    while (chapter + 1 < chapters.length && chapters[chapter + 1].$3 <= i) {
      chapter++;
    }
    final b = blocks[i];
    final skipped = b.skipped && !all;
    if (text.isNotEmpty) {
      text.write('\n\n');
      points += 2;
    }
    // Offsets count code points, as the desktop's do (#272): `cp` turns
    // the block's string indexes into those.
    final at = b.start = points;
    final cp = CodePoints(b.text);
    text.write(b.text);
    points += cp.length;
    if (!skipped) {
      read.add(chapter);
      words += _Reader._space.allMatches(b.text).length + 1;
    }
    for (final (s, e, bold) in b.styles) {
      emphasis.add(
        BookEmphasis(
          at + cp.point(s),
          at + cp.point(e),
          b.text.substring(s, e),
          bold: bold,
        ),
      );
    }
    final parts = <(int, int, List<String>)>[];
    for (final (s, e) in bookSentences(b.text, language: language)) {
      // The shape of the desktop's ids, in reading order.
      final id = 'b0:s${sentences.length}';
      sentences[id] = SentenceRange(at + cp.point(s), at + cp.point(e));
      for (final (a, z) in _pieces(b.text, s, e)) {
        if (parts.isNotEmpty && z - parts.last.$1 <= _maxChunk) {
          final (from, _, ids) = parts.last;
          if (ids.last != id) ids.add(id);
          parts.last = (from, z, ids);
        } else {
          parts.add((a, z, [id]));
        }
      }
    }
    for (final (a, z, ids) in parts) {
      chunks.add(
        TextChunk(
          id: 'c${chunks.length}',
          index: chunks.length,
          text: b.text.substring(a, z),
          sentenceIds: ids,
          isHeading: b.heading > 0,
          chapterId: 'ch$chapter',
          charStart: at + cp.point(a),
          charEnd: at + cp.point(z),
          skipped: skipped,
        ),
      );
    }
  }
  if (words == 0) throw EpubProblem.noText;
  return EpubText(
    chunks,
    BookText(
      chapters: [
        for (var i = 0; i < chapters.length; i++)
          BookChapter(
            id: 'ch$i',
            title: chapters[i].$1,
            level: chapters[i].$2,
            hasContent: read.contains(i),
          ),
      ],
      sentences: sentences,
      emphasis: emphasis,
      images: [
        for (final (block, image) in pictures)
          BookImage(
            name: image.name,
            charStart: block < blocks.length ? blocks[block].start : points,
            alt: image.alt,
            width: image.width,
            height: image.height,
          ),
      ],
    ),
    words,
  );
}

/// `text[start, end)`, cut into pieces that fit in a part: at a semicolon or
/// comma where there is one near the middle, else at a space.
List<(int, int)> _pieces(String text, int start, int end) {
  final out = <(int, int)>[];
  while (end - start > _maxChunk) {
    final n = ((end - start) / _maxChunk).ceil();
    final target = start + (end - start) ~/ n;
    final lo = start + (target - start) ~/ 2;
    final hi = math.min(start + _maxChunk, end - 1);
    int? cut;
    for (final at in _cuts) {
      for (final m in at.allMatches(text.substring(lo, hi))) {
        final c = lo + m.end;
        if (cut == null || (c - target).abs() < (cut - target).abs()) cut = c;
      }
      if (cut != null) break;
    }
    cut ??= hi;
    // Not through a character of two units.
    if (text.codeUnitAt(cut) & 0xFC00 == 0xDC00) cut--;
    var to = cut;
    while (to > start && text.codeUnitAt(to - 1) == 0x20) {
      to--;
    }
    out.add((start, to));
    start = cut;
    while (start < end && text.codeUnitAt(start) == 0x20) {
      start++;
    }
  }
  out.add((start, end));
  return out;
}

final _cuts = [RegExp(r'[;:—–；：]\s*'), RegExp(r'[,、，…]\s*'), RegExp(r'\s+')];
