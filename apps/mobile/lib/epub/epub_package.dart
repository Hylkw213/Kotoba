import 'dart:convert';
import 'dart:typed_data';

import 'package:html/dom.dart' as dom;
import 'package:html/parser.dart' as html;
import 'package:path/path.dart' as p;
import 'package:xml/xml.dart';

import '../protocol/visible_text.dart';
import 'encodings.dart';
import 'zip_file.dart';

class EpubItem {
  const EpubItem(this.id, this.path, this.type, this.properties);
  final String id, path, type;
  final Set<String> properties;
}

/// A line of the table of contents; [path] is the file it points to.
class TocEntry {
  const TocEntry(this.title, this.level, this.path, this.fragment);
  final String title;
  final int level;
  final String path;
  final String? fragment;
}

/// An EPUB's package: what is in it, in which order. The desktop's rules
/// (`packages/textpipe/textpipe/epub_reader.py`) that matter on the phone.
class EpubPackage {
  EpubPackage(this.zip) {
    _checkProtection();
    _opfPath = _findOpf();
    final opf = _xml(zip.read(_opfPath, limit: _maxXml)!);
    _readManifest(opf);
    _readMetadata(opf);
    for (final e in _named(opf, 'reference')) {
      final to = resolveHref(_opfPath, e.getAttribute('href') ?? '');
      final type = e.getAttribute('type')?.toLowerCase();
      if (to != null && type != null) guide.putIfAbsent(type, () => to);
    }
    toc = _readNav() ?? _readNcx(opf);
  }

  static const _maxXml = 16 << 20;
  final ZipFile zip;
  late final String _opfPath;
  final _byId = <String, EpubItem>{};
  final _byPath = <String, EpubItem>{};

  /// The files to read, in order, without the contents page.
  final spine = <EpubItem>[];
  final guide = <String, (String, String?)>{};
  late final List<TocEntry> toc;
  String title = '';
  List<String> authors = const [];
  String? language;
  String? _coverId;

  EpubItem? item(String path) => _byPath[path];

  // ---- protection --------------------------------------------------------

  /// Books with scrambled fonts are fine; anything else that is encrypted
  /// means DRM.
  void _checkProtection() {
    final raw = zip.read('META-INF/encryption.xml', limit: _maxXml);
    if (raw == null) return;
    final XmlDocument doc;
    try {
      doc = _xml(raw);
    } on EpubProblem {
      return;
    }
    const fonts = {
      'http://www.idpf.org/2008/embedding',
      'http://ns.adobe.com/pdf/enc#RC',
    };
    for (final e in _named(doc, 'EncryptedData')) {
      final how = _named(
        e,
        'EncryptionMethod',
      ).firstOrNull?.getAttribute('Algorithm');
      final what =
          _named(
            e,
            'CipherReference',
          ).firstOrNull?.getAttribute('URI')?.toLowerCase() ??
          '';
      if (fonts.contains(how) ||
          RegExp(r'\.(ttf|otf|woff2?)$').hasMatch(what)) {
        continue;
      }
      throw EpubProblem.protected;
    }
  }

  // ---- the package document ----------------------------------------------

  String _findOpf() {
    final raw = zip.read('META-INF/container.xml', limit: _maxXml);
    if (raw != null) {
      try {
        for (final e in _named(_xml(raw), 'rootfile')) {
          final to = resolveHref('', e.getAttribute('full-path') ?? '');
          if (to != null && zip.has(to.$1)) return to.$1;
        }
      } on EpubProblem {
        // maybe there is just one to choose from
      }
    }
    final all = zip.names.where((n) => n.toLowerCase().endsWith('.opf'));
    if (all.length == 1) return all.single;
    throw raw == null ? EpubProblem.notEpub : EpubProblem.damaged;
  }

  void _readManifest(XmlDocument opf) {
    for (final e in _named(opf, 'item')) {
      final id = e.getAttribute('id');
      final to = resolveHref(_opfPath, e.getAttribute('href') ?? '');
      if (id == null || to == null) continue;
      final item = EpubItem(
        id,
        to.$1,
        (e.getAttribute('media-type') ?? '').trim().toLowerCase(),
        {...(e.getAttribute('properties') ?? '').split(_ws)},
      );
      _byId.putIfAbsent(id, () => item);
      _byPath.putIfAbsent(item.path, () => item);
    }
    for (final e in _named(opf, 'itemref')) {
      final item = _byId[e.getAttribute('idref')];
      if (item == null || item.properties.contains('nav')) continue;
      if (_contentTypes.contains(item.type) ||
          _contentName.hasMatch(item.path)) {
        spine.add(item);
      }
    }
  }

  static const _contentTypes = {
    'application/xhtml+xml',
    'text/html',
    'application/xml',
    'text/xml',
  };
  static final _contentName = RegExp(
    r'\.(xhtml|html|htm|xml)$',
    caseSensitive: false,
  );

  void _readMetadata(XmlDocument opf) {
    // Only zero-width spaces and the like counts as empty, too (#275).
    String clean(XmlElement e) => visibleText(e.innerText.replaceAll(_ws, ' '));
    List<String> all(String name) => [
      for (final e in _named(opf, name))
        if (e.namespaceUri == 'http://purl.org/dc/elements/1.1/' &&
            clean(e).isNotEmpty)
          clean(e),
    ];
    title = all('title').firstOrNull ?? '';
    authors = all('creator');
    final l = all('language').firstOrNull;
    language = l == null || l == 'und' ? null : l.replaceAll('_', '-');
    for (final e in _named(opf, 'meta')) {
      if (e.getAttribute('name') == 'cover') {
        _coverId ??= e.getAttribute('content');
      }
    }
  }

  /// The cover's image file, when the book names one.
  EpubItem? get cover {
    for (final i in _byId.values) {
      if (i.properties.contains('cover-image')) return i;
    }
    final i = _byId[_coverId];
    return i != null && i.type.startsWith('image/') ? i : null;
  }

  // ---- contents ----------------------------------------------------------

  /// The EPUB 3 contents; null without one.
  List<TocEntry>? _readNav() {
    for (final item in _byId.values) {
      if (!item.properties.contains('nav')) continue;
      final Uint8List? raw;
      try {
        raw = zip.read(item.path, limit: _maxXml);
      } on EpubProblem {
        return null;
      }
      if (raw == null) return null;
      final navs = parseContent(raw).getElementsByTagName('nav');
      final nav =
          navs.where((n) => epubTypes(n).contains('toc')).firstOrNull ??
          navs.where((n) => n.id == 'toc').firstOrNull;
      final list = nav?.children.where((c) => c.localName == 'ol').firstOrNull;
      if (list == null) return null;
      final out = <TocEntry>[];
      void walk(dom.Element ol, int level) {
        if (level > 32) return;
        for (final li in ol.children.where((c) => c.localName == 'li')) {
          for (final c in li.children) {
            if (c.localName == 'ol') {
              walk(c, level + 1);
            } else {
              final a = c.localName == 'a' ? c : c.querySelector('a');
              _add(out, c.text, level, item.path, a?.attributes['href']);
            }
          }
        }
      }

      walk(list, 1);
      return out;
    }
    return null;
  }

  /// The EPUB 2 contents.
  List<TocEntry> _readNcx(XmlDocument opf) {
    final id = _named(opf, 'spine').firstOrNull?.getAttribute('toc');
    final item =
        _byId[id] ??
        _byId.values
            .where((i) => i.type == 'application/x-dtbncx+xml')
            .firstOrNull;
    if (item == null) return const [];
    final out = <TocEntry>[];
    try {
      final raw = zip.read(item.path, limit: _maxXml);
      if (raw == null) return const [];
      void walk(XmlElement parent, int level) {
        if (level > 32) return;
        for (final n in parent.childElements) {
          if (n.localName != 'navPoint') continue;
          String title = '', href = '';
          for (final c in n.childElements) {
            if (c.localName == 'navLabel') title = c.innerText;
            if (c.localName == 'content') href = c.getAttribute('src') ?? '';
          }
          _add(out, title, level, item.path, href);
          walk(n, level + 1);
        }
      }

      final map = _named(_xml(raw), 'navMap').firstOrNull;
      if (map != null) walk(map, 1);
    } on EpubProblem {
      return const []; // the headings will do
    }
    return out;
  }

  static void _add(
    List<TocEntry> out,
    String title,
    int level,
    String base,
    String? href,
  ) {
    final t = visibleText(title.replaceAll(_ws, ' '));
    final to = resolveHref(base, href ?? '');
    if (t.isNotEmpty && to != null) out.add(TocEntry(t, level, to.$1, to.$2));
  }
}

final _ws = RegExp(r'\s+');

Iterable<XmlElement> _named(XmlNode n, String name) =>
    n.descendantElements.where((e) => e.localName == name);

XmlDocument _xml(Uint8List raw) {
  try {
    // Never looks anything up outside the file; unknown entities stay text.
    return XmlDocument.parse(
      decodeText(raw).trimLeft(),
      entityMapping: const XmlDefaultEntityMapping.html5(),
    );
  } on EpubProblem {
    rethrow;
  } catch (_) {
    throw EpubProblem.damaged;
  }
}

final _declared = RegExp(r'''^\s*<\?xml[^>]*?encoding\s*=\s*["']([\w.-]+)''');

/// Encodings with thousands of characters, whose tables the phone hasn't.
final _tooLarge = RegExp(
  r'^(x-)?(shift-?jis|sjis|ms-?kanji|ms932|windows-(31j|932|936|949|950)|'
  r'cp(932|936|949|950)|euc-|iso-2022-|gb|big5|ks-c-5601|uhc|hz)',
);

/// The name [declared] goes by in [encodingTables].
String _encodingName(String declared) {
  final n = declared.toLowerCase().replaceAll('_', '-');
  return switch (n) {
    'latin1' || 'latin-1' || 'iso8859-1' || 'ascii' => 'iso-8859-1',
    'latin2' || 'latin-2' => 'iso-8859-2',
    'latin9' || 'latin-9' => 'iso-8859-15',
    'tis-620' || 'iso-8859-11' => 'windows-874',
    _ =>
      n
          .replaceFirst(RegExp(r'^(x-)?cp-?(?=125\d$|874$)'), 'windows-')
          .replaceFirst(RegExp(r'^iso-?8859-?(?=\d)'), 'iso-8859-'),
  };
}

/// Text as its byte order mark or XML declaration says; UTF-8 without. Throws
/// [EpubProblem.oldEncoding] for one the phone can't read.
String decodeText(Uint8List b) {
  if (b.length >= 2 &&
      (b[0] == 0xFF && b[1] == 0xFE || b[0] == 0xFE && b[1] == 0xFF)) {
    final d = ByteData.sublistView(b);
    final e = b[0] == 0xFF ? Endian.little : Endian.big;
    return String.fromCharCodes([
      for (var i = 2; i + 1 < b.length; i += 2) d.getUint16(i, e),
    ]);
  }
  final head = latin1.decode(
    Uint8List.sublistView(b, 0, b.length.clamp(0, 200)),
  );
  final name = _encodingName(_declared.firstMatch(head)?.group(1) ?? 'utf-8');
  if (name == 'iso-8859-1' || name == 'windows-1252' || name == 'us-ascii') {
    return String.fromCharCodes([
      for (final c in b) c >= 0x80 && c < 0xA0 ? _cp1252[c - 0x80] : c,
    ]);
  }
  final table = encodingTables[name];
  final tooLarge = _tooLarge.hasMatch(name);
  // Some books say so of text that is UTF-8 all the same.
  if ((table != null || tooLarge) && !_isUtf8(b)) {
    if (table == null) throw EpubProblem.oldEncoding;
    return String.fromCharCodes([
      for (final c in b) c < 0x80 ? c : table.codeUnitAt(c - 0x80),
    ]);
  }
  final s = utf8.decode(b, allowMalformed: true);
  return s.startsWith('\uFEFF') ? s.substring(1) : s;
}

/// Whether [b] is right as UTF-8 (and isn't Japanese in ASCII with escapes).
bool _isUtf8(Uint8List b) {
  try {
    return !utf8.decode(b).contains('\x1B');
  } on FormatException {
    return false;
  }
}

const _cp1252 = [
  0x20AC, 0x81, 0x201A, 0x192, 0x201E, 0x2026, 0x2020, 0x2021, //
  0x2C6, 0x2030, 0x160, 0x2039, 0x152, 0x8D, 0x17D, 0x8F,
  0x90, 0x2018, 0x2019, 0x201C, 0x201D, 0x2022, 0x2013, 0x2014,
  0x2DC, 0x2122, 0x161, 0x203A, 0x153, 0x9D, 0x17E, 0x178,
];

final _selfClosed = RegExp(
  r'''<([A-Za-z][\w:.-]*)((?:\s+[^\s=>/"']+(?:\s*=\s*(?:"[^"]*"|'[^']*'))?)*)\s*/>''',
);
const _void = {
  'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', //
  'meta', 'param', 'source', 'track', 'wbr',
};

/// Parses a page of the book. As HTML, which takes whatever books come with;
/// XHTML's `<title/>` would swallow the page there, so those are written out.
dom.Document parseContent(Uint8List raw) => html.parse(
  decodeText(raw).replaceAllMapped(_selfClosed, (m) {
    final tag = m[1]!;
    return _void.contains(tag.toLowerCase()) ? m[0]! : '<$tag${m[2]}></$tag>';
  }),
);

/// The `epub:type` and `role` of [e] ("doc-noteref" reads as "noteref").
Set<String> epubTypes(dom.Element e) => {
  for (final t in (e.attributes['epub:type'] ?? '').split(_ws))
    if (t.isNotEmpty) t.toLowerCase(),
  for (final r in (e.attributes['role'] ?? '').split(_ws))
    if (r.startsWith('doc-')) r.substring(4),
};

final _scheme = RegExp(r'^[A-Za-z][A-Za-z0-9+.-]*:');

/// Where [href], written in [base], points: a file in the book and an
/// optional place in it. Null for the network and for paths outside the book.
(String, String?)? resolveHref(String base, String href) {
  href = href.trim();
  final hash = href.indexOf('#');
  var path = hash < 0 ? href : href.substring(0, hash);
  var fragment = hash < 0 ? null : href.substring(hash + 1);
  if (path.isEmpty || path.startsWith('/') || _scheme.hasMatch(path)) {
    return null;
  }
  path = path.split('?').first;
  try {
    path = Uri.decodeComponent(path);
    if (fragment != null) fragment = Uri.decodeComponent(fragment);
  } catch (_) {} // a stray %: as written
  if (path.contains('\\') || path.contains('\x00')) return null;
  final full = p.posix.normalize(p.posix.join(p.posix.dirname(base), path));
  if (full == '.' || full == '..' || full.startsWith('../')) return null;
  return (full, fragment == null || fragment.isEmpty ? null : fragment);
}
