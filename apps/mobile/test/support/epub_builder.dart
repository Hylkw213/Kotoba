import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

/// A zip with [files]; [claim] writes another unpacked size in its headers.
Uint8List zipOf(
  Map<String, List<int>> files, {
  Map<String, int> claim = const {},
  int flags = 0,
}) {
  final out = BytesBuilder(), dir = BytesBuilder();
  void u(BytesBuilder b, int v, int n) {
    for (var i = 0; i < n; i++) {
      b.addByte(v >> (8 * i) & 0xFF);
    }
  }

  for (final MapEntry(key: name, value: data) in files.entries) {
    final n = utf8.encode(name);
    final z = ZLibEncoder(raw: true).convert(data);
    final at = out.length;
    void head(BytesBuilder b) {
      u(b, 20, 2);
      u(b, flags, 2);
      u(b, 8, 2);
      u(b, 0, 8); // time, date, crc: not looked at
      u(b, z.length, 4);
      u(b, claim[name] ?? data.length, 4);
      u(b, n.length, 2);
      u(b, 0, 2);
    }

    u(out, 0x04034b50, 4);
    head(out);
    out
      ..add(n)
      ..add(z);
    u(dir, 0x02014b50, 4);
    u(dir, 20, 2);
    head(dir);
    u(dir, 0, 10);
    u(dir, at, 4);
    dir.add(n);
  }
  final at = out.length, d = dir.takeBytes();
  out.add(d);
  u(out, 0x06054b50, 4);
  u(out, 0, 4);
  u(out, files.length, 2);
  u(out, files.length, 2);
  u(out, d.length, 4);
  u(out, at, 4);
  u(out, 0, 2);
  return out.takeBytes();
}

/// The first bytes of a PNG: all that is looked at.
List<int> png(int width, int height) => [
  0x89, 0x50, 0x4E, 0x47, 13, 10, 26, 10, 0, 0, 0, 13, 73, 72, 68, 82, //
  0, 0, width >> 8, width & 255, 0, 0, height >> 8, height & 255,
  ...List.filled(20, 0),
];

String page(String body, {String attributes = ''}) =>
    '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE html>\n'
    '<html xmlns="http://www.w3.org/1999/xhtml" '
    'xmlns:epub="http://www.idpf.org/2007/ops"><head><title/></head>'
    '<body $attributes>$body</body></html>';

/// An EPUB with [pages] as `OEBPS/<name>`. [nav] is the EPUB 3 contents, [ncx]
/// the EPUB 2 one: (title, target) pairs.
Uint8List epubOf(
  Map<String, String> pages, {
  String title = 'A Book',
  String? author = 'An Author',
  String? language = 'en',
  List<(String, String)>? nav,
  List<(String, String)>? ncx,
  Map<String, List<int>> files = const {},
  Map<String, String> properties = const {},
  String metadata = '',
  Map<String, List<int>> outside = const {},
  Map<String, int> claim = const {},
}) {
  String type(String n) => n.endsWith('.png') ? 'image/png' : 'text/css';
  final opf =
      '''<?xml version="1.0"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>$title</dc:title>
${author == null ? '' : '<dc:creator>$author</dc:creator>'}
${language == null ? '' : '<dc:language>$language</dc:language>'}$metadata</metadata>
<manifest>
${[for (final n in pages.keys) '<item id="$n" href="${Uri.encodeFull(n)}" media-type="application/xhtml+xml"/>'].join('\n')}
${[for (final n in files.keys) '<item id="$n" href="$n" media-type="${type(n)}" properties="${properties[n] ?? ''}"/>'].join('\n')}
${nav == null ? '' : '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'}
${ncx == null ? '' : '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'}
</manifest>
<spine ${ncx == null ? '' : 'toc="ncx"'}>${nav == null ? '' : '<itemref idref="nav"/>'}
${[for (final n in pages.keys) '<itemref idref="$n"/>'].join()}</spine></package>''';
  return zipOf({
    'mimetype': utf8.encode('application/epub+zip'),
    'META-INF/container.xml': utf8.encode(
      '<?xml version="1.0"?><container xmlns="urn:oasis:names:tc:'
      'opendocument:xmlns:container"><rootfiles><rootfile '
      'full-path="OEBPS/content.opf" '
      'media-type="application/oebps-package+xml"/></rootfiles></container>',
    ),
    'OEBPS/content.opf': utf8.encode(opf),
    if (nav != null)
      'OEBPS/nav.xhtml': utf8.encode(
        page(
          '<nav epub:type="toc"><ol>'
          '${[for (final (t, h) in nav) '<li><a href="$h">$t</a></li>'].join()}'
          '</ol></nav>',
        ),
      ),
    if (ncx != null)
      'OEBPS/toc.ncx': utf8.encode(
        '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/"><navMap>'
        '${[for (final (t, h) in ncx) '<navPoint><navLabel><text>$t</text></navLabel><content src="$h"/></navPoint>'].join()}'
        '</navMap></ncx>',
      ),
    for (final e in pages.entries) 'OEBPS/${e.key}': utf8.encode(e.value),
    for (final e in files.entries) 'OEBPS/${e.key}': e.value,
    ...outside,
  }, claim: claim);
}

/// Two chapters, a note, a picture and a cover.
Uint8List smallBook({String language = 'en'}) => epubOf(
  {
    'one.xhtml': page(
      '<h1>The Mill</h1><p>Mr. Smith walked <i>slowly</i> home.'
      '<a epub:type="noteref" href="#n1">1</a> It was late.</p>'
      '<p><img src="mill.png" alt="A mill"/></p>'
      '<aside epub:type="footnote" id="n1"><p>1. Not really.</p></aside>',
    ),
    'two.xhtml': page(
      '<h1>The River</h1><p>“Why?” she asked. Nobody knew.</p>'
      '<p>The river went on.</p>',
    ),
  },
  title: 'The Mill and the River',
  language: language,
  nav: [('The Mill', 'one.xhtml'), ('The River', 'two.xhtml')],
  files: {'mill.png': png(200, 100), 'cover.png': png(300, 450)},
  properties: {'cover.png': 'cover-image'},
);
