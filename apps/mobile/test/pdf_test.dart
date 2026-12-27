// PDFs read on the phone (#344): the text without what repeats on every
// page, lines and words joined again, chapters, and what it can't read.
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/epub/zip_file.dart' show EpubProblem;
import 'package:kotoba_companion/pdf/pdf_book.dart';
import 'package:kotoba_companion/pdf/pdf_objects.dart';

PdfBook _sample(String name) => readPdf(
  PdfDocument.open(File('../../samples/$name.pdf').readAsBytesSync()),
);

/// A PDF of [pages], each a content stream, with Helvetica as /F1 and
/// Helvetica-Bold as /F2. [xref]: a correct cross-reference table.
Uint8List _pdf(
  List<String> pages, {
  bool xref = true,
  String extraTrailer = '',
  String? toUnicode,
  bool oneByte = false,
}) {
  final objects = <String>[
    '<< /Type /Catalog /Pages 2 0 R >>',
    '<< /Type /Pages /Kids [${[for (var i = 0; i < pages.length; i++) '${5 + 2 * i} 0 R'].join(' ')}] /Count ${pages.length} >>',
    '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>',
    toUnicode == null
        ? '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>'
        : oneByte
        ? '<< /Type /Font /Subtype /TrueType /BaseFont /Some /ToUnicode ${5 + 2 * pages.length} 0 R >>'
        : '<< /Type /Font /Subtype /Type0 /BaseFont /Some-CJK /Encoding /Identity-H /ToUnicode ${5 + 2 * pages.length} 0 R >>',
  ];
  for (var i = 0; i < pages.length; i++) {
    objects.add(
      '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] '
      '/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> '
      '/Contents ${6 + 2 * i} 0 R >>',
    );
    final c = pages[i];
    objects.add('<< /Length ${c.length} >>\nstream\n$c\nendstream');
  }
  if (toUnicode != null) {
    objects.add(
      '<< /Length ${toUnicode.length} >>\nstream\n$toUnicode\nendstream',
    );
  }
  final out = StringBuffer('%PDF-1.4\n');
  final offsets = <int>[];
  for (var i = 0; i < objects.length; i++) {
    offsets.add(out.length);
    out.write('${i + 1} 0 obj\n${objects[i]}\nendobj\n');
  }
  final at = out.length;
  out.write('xref\n0 ${objects.length + 1}\n0000000000 65535 f \n');
  for (final o in offsets) {
    out.write('${(xref ? o : o + 7).toString().padLeft(10, '0')} 00000 n \n');
  }
  out.write(
    'trailer\n<< /Size ${objects.length + 1} /Root 1 0 R $extraTrailer >>\n'
    'startxref\n$at\n%%EOF\n',
  );
  return Uint8List.fromList(latin1.encode(out.toString()));
}

/// A page of body lines from the top, with a running head and a page
/// number.
String _page(int n, List<String> lines, {String head = 'A RUNNING HEAD'}) {
  final b = StringBuffer('BT /F1 9 Tf 72 770 Td ($head) Tj ET\n');
  b.write('BT /F1 9 Tf 300 30 Td ($n) Tj ET\n');
  b.write('BT /F1 11 Tf 14 TL 72 700 Td\n');
  for (final l in lines) {
    b.write('($l) Tj T*\n');
  }
  b.write('ET');
  return b.toString();
}

void main() {
  group('the samples, next to what the desktop makes of them', () {
    test('a novel: running head and page numbers gone, chapters', () {
      final b = _sample('book');
      expect(b.title, 'The Strange Case of Dr. Jekyll and Mr. Hyde');
      expect(b.authors, ['Robert Louis Stevenson']);
      final chapters = [for (final c in b.text.book.chapters) c.title];
      // As the desktop: the title page, then ten chapters.
      expect(chapters, hasLength(11));
      expect(chapters[1], 'Chapter: Story Of The Door');
      expect(
        chapters.last,
        'Chapter: Henry Jekyll’S Full Statement Of The Case',
      );
      final texts = [for (final x in b.blocks) x.text];
      // The desktop has 352 paragraphs, word for word the same text.
      expect(texts.length, inInclusiveRange(340, 365));
      expect(
        texts.where((t) => t == 'THE STRANGE CASE OF DR. JEKYLL AND MR. HYDE'),
        isEmpty,
      );
      expect(texts.where((t) => RegExp(r'^\d+$').hasMatch(t)), isEmpty);
      expect(texts[3], startsWith('Mr. Utterson the lawyer was a man'));
      expect(
        texts[3],
        endsWith('he never marked a shade of change in his demeanour.'),
      );
      // A paragraph over a page break is one paragraph.
      expect(
        texts.where((t) => t.startsWith('And then all of a sudden')),
        isEmpty,
      );
      expect(b.text.chunks.every((c) => c.text.length <= 300), isTrue);
    });

    test('the outline names the chapters; hyphens and notes', () {
      final b = _sample('outline');
      expect(b.title, 'The Annex Diaries (sample outline PDF)');
      expect(
        [for (final c in b.text.book.chapters) c.title],
        [
          'Chapter One: The Discovery',
          'Chapter Two: The Letter',
          'Chapter Three: The Return',
        ],
      );
      final all = b.blocks.map((x) => x.text).join('\n');
      // A word over two lines is one word; a hyphen of its own stays.
      expect(all, contains('self-aware'));
      // A footnote is shown, not read.
      final note = b.blocks.singleWhere((x) => x.text.startsWith('1 See'));
      expect(note.skipped, isTrue);
    });

    test('two columns in reading order, without citations', () {
      final b = _sample('paper');
      expect(b.title, startsWith('Knowledge-Infused LLM-Powered'));
      expect(
        [for (final c in b.text.book.chapters) c.title],
        containsAllInOrder(['Introduction', 'Method', 'Results', 'Conclusion']),
      );
      final texts = [for (final x in b.blocks) x.text];
      final intro = texts.indexOf('I. INTRODUCTION');
      expect(intro, greaterThan(0));
      expect(b.blocks[intro].heading, greaterThan(0));
      expect(texts[intro + 1], startsWith('Effective diabetes management'));
      final all = texts.join('\n');
      expect(all, isNot(contains('[1]')));
      expect(all, contains('strategies are essential.'));
      // Not the arXiv stamp up the margin.
      expect(all, isNot(contains('arXiv:2402')));
      // Authors without their affiliation marks.
      expect(all, contains('Mahyar Abbasian, Zhongqi Yang'));
    });

    test('a scan says so', () {
      expect(() => _sample('scanned'), throwsA(EpubProblem.scanned));
    });
  });

  group('reading', () {
    test('a word cut over two lines and over a page is whole again', () {
      final b = readPdf(
        PdfDocument.open(
          _pdf([
            _page(1, [
              'It was a dark and stormy night; the rain fell in tor-',
              'rents, except at occasional intervals, when it was',
            ]),
            _page(2, [
              'checked by a violent gust of wind.',
              '',
              'Another paragraph.',
            ]),
            _page(3, ['The third page ends it.']),
          ]),
        ),
      );
      final texts = [for (final x in b.blocks) x.text];
      expect(
        texts.first,
        'It was a dark and stormy night; the rain fell in '
        'torrents, except at occasional intervals, when it was checked by '
        'a violent gust of wind.',
      );
      expect(texts, isNot(contains('A RUNNING HEAD')));
      expect(texts.where((t) => RegExp(r'^\d$').hasMatch(t)), isEmpty);
    });

    test('a bigger line is a heading and starts a chapter', () {
      final b = readPdf(
        PdfDocument.open(
          _pdf([
            'BT /F2 20 Tf 72 700 Td (One) Tj ET\n'
                'BT /F1 11 Tf 72 670 Td (First words.) Tj ET',
            'BT /F2 20 Tf 72 700 Td (Two) Tj ET\n'
                'BT /F1 11 Tf 72 670 Td (More words.) Tj ET',
          ]),
        ),
      );
      expect([for (final c in b.text.book.chapters) c.title], ['One', 'Two']);
      expect(b.blocks.first.heading, 1);
      expect(b.title, 'One');
    });

    test('words placed apart get their space; kerning does not', () {
      final b = readPdf(
        PdfDocument.open(
          _pdf(['BT /F1 11 Tf 72 700 Td [(Hel) -20 (lo) -400 (world.)] TJ ET']),
        ),
      );
      expect(b.blocks.single.text, 'Hello world.');
    });

    test('three indented paragraphs on a page are paragraphs', () {
      const long = 'All of the river lay still in the grey light of morning.';
      final b = StringBuffer('BT /F1 11 Tf 14 TL 72 700 Td\n');
      for (var i = 0; i < 4; i++) {
        b.write('16 0 Td (Paragraph $i. $long) Tj -16 0 Td T*\n');
        b.write('($long And $i went on) Tj T*\n');
        b.write(i == 1 ? '(and said:) Tj T*\n' : '(until noon.) Tj T*\n');
      }
      final doc = readPdf(PdfDocument.open(_pdf(['${b}ET'])));
      expect(
        [for (final x in doc.blocks) x.text.substring(0, 12)],
        ['Paragraph 0.', 'Paragraph 1.', 'Paragraph 2.', 'Paragraph 3.'],
      );
    });

    test('a narrow column of centred lines is one paragraph', () {
      const long = 'All of the river lay still in the grey light of morning.';
      final doc = readPdf(
        PdfDocument.open(
          _pdf([
            'BT /F1 11 Tf 14 TL 72 700 Td ($long) Tj T* ($long) Tj T* '
                '($long) Tj 20 -80 Td (I had a spinach) Tj 5 -14 Td '
                '(and banana) Tj -3 -14 Td (smoothie for) Tj ET',
          ]),
        ),
      );
      expect(doc.blocks.last.text, 'I had a spinach and banana smoothie for');
    });

    test('Japanese: no spaces where a line ends, and real characters', () {
      // Written as Chrome does it, with radicals for some characters.
      const text = '⻑い⽇にその⼾を⾒ました。次の';
      final map = StringBuffer('1 begincodespacerange <0000> <FFFF> ')
        ..write('endcodespacerange ${text.length} beginbfchar\n');
      for (final (i, c) in text.codeUnits.indexed) {
        map.write('<${(i + 1).toRadixString(16).padLeft(4, '0')}> ');
        map.write('<${c.toRadixString(16).padLeft(4, '0')}>\n');
      }
      map.write('endbfchar');
      String hex(int from, int to) => [
        for (var i = from; i < to; i++)
          (i + 1).toRadixString(16).padLeft(4, '0'),
      ].join();
      final doc = readPdf(
        PdfDocument.open(
          _pdf([
            'BT /F2 12 Tf 16 TL 72 700 Td <${hex(0, 9)}> Tj T* '
                '<${hex(9, text.length)}> Tj T* <${hex(0, 5)}> Tj ET',
          ], toUnicode: '$map'),
        ),
      );
      expect(doc.blocks.single.text, '長い日にその戸を見ました。次の長い日にそ');
    });

    test('the standard fonts have their own widths when none are given', () {
      // "ill" is narrow and "Wom" wide: a guess glues or splits them.
      final doc = readPdf(
        PdfDocument.open(
          _pdf([
            'BT /F1 10 Tf 72 700 Td (ill) Tj 9.4 0 Td (will) Tj '
                '18 0 Td (Wom) Tj 23.33 0 Td (bat) Tj ET',
          ]),
        ),
      );
      expect(doc.blocks.single.text, 'ill will Wombat');
    });

    test('references inside arrays in arrays, and dictionaries there', () {
      Object? read(String s) =>
          PdfLexer(Uint8List.fromList(s.codeUnits)).next();
      final a = read('[(ch1) [5 0 R /XYZ null 700 0] << /W 9 0 R >> 1 2 true]');
      a as List;
      expect((a[1] as List).first, const PdfRef(5, 0));
      expect((a[1] as List)[2], isNull);
      expect((a[2] as PdfDict)['W'], const PdfRef(9, 0));
      expect(a.sublist(3), [1, 2, true]);
    });

    test('a font with one byte a letter, whose map says two', () {
      final doc = readPdf(
        PdfDocument.open(
          _pdf(
            ['BT /F2 11 Tf 72 700 Td (ABBA) Tj ET'],
            toUnicode:
                '1 begincodespacerange <0000> <FFFF> endcodespacerange '
                '2 beginbfchar <0041> <0078> <0042> <0079> endbfchar',
            oneByte: true,
          ),
        ),
      );
      expect(doc.blocks.single.text, 'xyyx');
    });

    test('a font with a ToUnicode map', () {
      const map =
          '/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n'
          '1 begincodespacerange <0000> <FFFF> endcodespacerange\n'
          '2 beginbfchar <0001> <0048> <0002> <0069> endbfchar\n'
          '1 beginbfrange <0003> <0004> <0021> endbfrange\n'
          'endcmap end end';
      final b = readPdf(
        PdfDocument.open(
          _pdf(['BT /F2 11 Tf 72 700 Td <000100020003> Tj ET'], toUnicode: map),
        ),
      );
      expect(b.blocks.single.text, 'Hi!');
    });

    test('a damaged cross-reference table is rebuilt', () {
      final b = readPdf(
        PdfDocument.open(
          _pdf(['BT /F1 11 Tf 72 700 Td (Still here.) Tj ET'], xref: false),
        ),
      );
      expect(b.blocks.single.text, 'Still here.');
    });

    test('compressed streams and object streams', () {
      // Built by hand: a page whose content is deflated, in a file whose
      // objects sit in an object stream found through an xref stream.
      final content = zlib.encode(
        latin1.encode('BT /F1 11 Tf 72 700 Td (Packed away.) Tj ET'),
      );
      const inner = [
        '<< /Type /Catalog /Pages 2 0 R >>',
        '<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
        '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] '
            '/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>',
        '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
      ];
      final head = StringBuffer();
      final body = StringBuffer();
      for (var i = 0; i < inner.length; i++) {
        head.write('${i + 1} ${body.length} ');
        body.write('${inner[i]}\n');
      }
      final objstm = latin1.encode('$head\n$body');
      final first = '$head\n'.length;
      final out = BytesBuilder()..add(latin1.encode('%PDF-1.5\n'));
      final o5 = out.length;
      out.add(
        latin1.encode(
          '5 0 obj\n<< /Length ${content.length} /Filter /FlateDecode >>\nstream\n',
        ),
      );
      out.add(content);
      out.add(latin1.encode('\nendstream\nendobj\n'));
      final o6 = out.length;
      out.add(
        latin1.encode(
          '6 0 obj\n<< /Type /ObjStm /N 4 /First $first /Length ${objstm.length} >>\nstream\n',
        ),
      );
      out.add(objstm);
      out.add(latin1.encode('\nendstream\nendobj\n'));
      final o7 = out.length;
      // W [1 2 1]: its type, then two bytes and one.
      final rows = <int>[
        0, 0, 0, 0, //
        2, 0, 6, 0, 2, 0, 6, 1, 2, 0, 6, 2, 2, 0, 6, 3,
        1, o5 >> 8, o5 & 0xFF, 0,
        1, o6 >> 8, o6 & 0xFF, 0,
        1, o7 >> 8, o7 & 0xFF, 0,
      ];
      out.add(
        latin1.encode(
          '7 0 obj\n<< /Type /XRef /Size 8 /W [1 2 1] /Root 1 0 R /Length ${rows.length} >>\nstream\n',
        ),
      );
      out.add(rows);
      out.add(latin1.encode('\nendstream\nendobj\nstartxref\n$o7\n%%EOF\n'));
      final b = readPdf(PdfDocument.open(out.takeBytes()));
      expect(b.blocks.single.text, 'Packed away.');
    });

    test('copy-protected, not a PDF, nothing in it', () {
      expect(
        () =>
            PdfDocument.open(_pdf(['BT ET'], extraTrailer: '/Encrypt 99 0 R')),
        throwsA(EpubProblem.protected),
      );
      expect(
        () => PdfDocument.open(Uint8List.fromList(utf8.encode('hello'))),
        throwsA(EpubProblem.notPdf),
      );
      expect(
        () => readPdf(PdfDocument.open(_pdf(['BT ET']))),
        throwsA(EpubProblem.noText),
      );
    });
  });

  test('importPdfHere writes the text as the player reads it', () {
    final tmp = Directory.systemTemp.createTempSync('kotoba_pdf');
    addTearDown(() => tmp.deleteSync(recursive: true));
    final b = importPdfHere('../../samples/outline.pdf', tmp.path);
    expect(b.title, 'The Annex Diaries (sample outline PDF)');
    expect(b.words, greaterThan(100));
    final chunks =
        jsonDecode(File('${tmp.path}/chunks.json').readAsStringSync()) as List;
    expect(chunks, isNotEmpty);
    final text =
        jsonDecode(File('${tmp.path}/text.json').readAsStringSync()) as Map;
    expect((text['chapters'] as List), hasLength(3));
  });
}
