// Reading an EPUB on the phone itself.
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/epub/encodings.dart';
import 'package:kotoba_companion/epub/epub_import.dart';
import 'package:kotoba_companion/epub/epub_package.dart';
import 'package:kotoba_companion/epub/epub_text.dart';
import 'package:kotoba_companion/epub/sentences.dart';
import 'package:kotoba_companion/epub/zip_file.dart';
import 'package:kotoba_companion/player/logic/read_along.dart';

import 'support/epub_builder.dart';

late Directory tmp;

EpubText read(Uint8List epub) {
  final f = File('${tmp.path}/b.epub')..writeAsBytesSync(epub);
  final zip = ZipFile.open(f);
  try {
    return readEpubText(
      EpubPackage(zip),
      saveImage: (item, _) => (name: 'x.png', width: 100, height: 100),
    );
  } finally {
    zip.close();
  }
}

List<String> spoken(EpubText t) => [
  for (final c in t.chunks)
    if (!c.skipped) c.text,
];
List<String> skipped(EpubText t) => [
  for (final c in t.chunks)
    if (c.skipped) c.text,
];
List<String> titles(EpubText t) => [
  for (final c in t.book.chapters)
    if (c.hasContent) c.title,
];

Matcher fails(EpubProblem p) => throwsA(same(p));

void main() {
  setUp(() => tmp = Directory.systemTemp.createTempSync('kotoba-epub'));
  tearDown(() => tmp.deleteSync(recursive: true));

  group('text', () {
    test('EPUB 3: chapters, notes left out, a picture in its place', () {
      final t = read(smallBook());
      expect(titles(t), ['The Mill', 'The River']);
      expect(spoken(t), [
        'The Mill',
        'Mr. Smith walked slowly home. It was late.',
        'The River',
        '“Why?” she asked. Nobody knew.',
        'The river went on.',
      ]);
      expect(skipped(t), ['1. Not really.']);
      expect(t.chunks.first.isHeading, isTrue);
      expect(t.chunks[1].chapterId, 'ch0');
      expect(t.chunks.last.chapterId, 'ch1');
      // Above what came after it.
      expect(t.book.images.single.charStart, t.chunks[2].charStart);
      expect(t.book.images.single.alt, 'A mill');
    });

    test('the player finds the sentences and italics', () {
      final t = read(smallBook());
      final c = t.chunks[1];
      expect(
        [
          for (final s in exactSpans(c, t.book)!)
            c.text.substring(s.start, s.end),
        ],
        ['Mr. Smith walked slowly home.', 'It was late.'],
      );
      final s = styledSpans(c, t.book.emphasis).single;
      expect(c.text.substring(s.start, s.end), 'slowly');
      expect(s.italic, isTrue);
    });

    test('EPUB 2: contents from the NCX, places inside one file', () {
      final t = read(
        epubOf(
          {
            'all in one.html': page(
              '<h2 id="a">I</h2><p>First.</p>'
              '<h2><a name="b"></a>II</h2><p>Second.</p>',
            ),
          },
          ncx: [
            ('One &amp; only', 'all%20in%20one.html#a'),
            ('Two', 'all%20in%20one.html#b'),
          ],
        ),
      );
      expect(titles(t), ['One & only', 'Two']);
      expect(t.chunks[1].chapterId, 'ch0');
      expect(t.chunks[2].chapterId, 'ch1');
    });

    test('without contents the headings make the chapters', () {
      final t = read(
        epubOf({
          'a.xhtml': page(
            '<p>Before.</p><h1>One</h1><p>a</p><h1>Two</h1><p>b</p>',
          ),
        }),
      );
      expect(titles(t), ['A Book', 'One', 'Two']);
    });

    test('front matter, printed contents and a license are not read', () {
      final t = read(
        epubOf({
          'front.xhtml': page(
            '<section epub:type="copyright-page"><p>© 2020</p></section>',
          ),
          'toc.xhtml': page(
            '<h2>Contents</h2><table>'
            '${[for (var i = 1; i < 6; i++) '<tr><td><a href="a.xhtml#$i">$i.</a></td><td>A long title of a chapter</td></tr>'].join()}'
            '</table>',
          ),
          'a.xhtml': page(
            '<p>The text.</p><section class="pg-boilerplate"><p>License</p>'
            '</section>',
          ),
        }),
      );
      expect(spoken(t), ['The text.']);
    });

    test('hidden text is not read, a hidden title or note stays', () {
      final t = read(
        epubOf({
          'a.xhtml': page(
            '<h2 hidden="hidden">One</h2>'
            '<p>Seen <span style="visibility:hidden">not </span>this.</p>'
            '<p style="color:red; Display: none">No.</p>'
            '<div hidden="hidden"><p>No.</p></div>'
            '<p style="display:block">Yes.</p>'
            '<aside epub:type="footnote" hidden="hidden"><p>A note.</p></aside>',
          ),
        }),
      );
      expect(spoken(t), ['One', 'Seen this.', 'Yes.']);
      expect(skipped(t), ['A note.']);
    });

    test('what the stylesheet hides with a class is not read', () {
      final t = read(
        epubOf(
          {
            'a.xhtml':
                '<html><head><link rel="stylesheet" href="css/s.css"/></head><body>'
                '<p class="a hid">No.</p><p>vis<span class="off">no</span>ible</p>'
                '<p class="off">Yes.</p><div class="veil"><p>No.</p></div>'
                '<p class="gone">Shown when asked.</p><p class="later">Later.</p>'
                '<p class="hid" style="display: block">Own style.</p>'
                '<h2 class="hid">Two</h2></body></html>',
          },
          files: {
            'css/s.css': utf8.encode(
              '/* x */ @import url(a.css); .hid, span.off { color: red; display: none !important } '
              '.veil { visibility: hidden } .gone { display: none } '
              '.gone:target, div.x > .gone { display: block } .hid::before { display: block } '
              '@media print { p { display: none } } '
              '.later { display: none } p.later { display: block }',
            ),
          },
        ),
      );
      expect(spoken(t), [
        'visible',
        'Yes.',
        'Shown when asked.',
        'Later.',
        'Own style.',
        'Two',
      ]);
    });

    test('a list with a few links in it is read', () {
      final t = read(
        epubOf({
          'a.xhtml': page(
            '<ul>${[for (var i = 0; i < 5; i++) '<li>See <a href="b.html#$i">$i</a> about ${'something else ' * 12}</li>'].join()}</ul>',
          ),
        }),
      );
      expect(skipped(t), isEmpty);
    });

    test('footnote markers go, other numbers and links stay', () {
      final t = read(
        epubOf({
          'a.xhtml': page(
            '<p>One<sup><a href="n.html#fn1">1</a></sup> two'
            '<a href="#note2">[2]</a> x<sup>2</sup> and '
            '<a href="b.html#part">part 3</a>.</p>',
          ),
        }),
      );
      expect(spoken(t), ['One two x2 and part 3.']);
    });

    test('Japanese: sentences without spaces, readings not said twice', () {
      final t = read(
        epubOf({
          'a.xhtml': page('<p><ruby>下人<rt>げにん</rt></ruby>が来た。雨がやんだ。「誰だ。」</p>'),
        }, language: 'ja'),
      );
      expect(spoken(t), ['下人が来た。雨がやんだ。「誰だ。」']);
      expect(exactSpans(t.chunks.single, t.book), hasLength(3));
    });

    test('a very long sentence is spread over parts, nothing lost', () {
      final text = List.generate(
        400,
        (i) => i % 9 == 8 ? 'word,' : 'word',
      ).join(' ');
      final t = read(epubOf({'a.xhtml': page('<p>$text</p>')}));
      expect(t.chunks.length, greaterThan(5));
      expect(t.chunks.every((c) => c.text.length <= 300), isTrue);
      expect(spoken(t).join(' '), text);
      expect({for (final c in t.chunks) ...c.sentenceIds}, hasLength(1));
    });

    test(
      'sloppy pages: self-closed tags, entities, loose text, old encoding',
      () {
        final latin = latin1.encode(
          '<?xml version="1.0" encoding="iso-8859-1"?><html><head><title/>'
          '</head><body>Caf\u00e9&nbsp;noir<br/>now<p/>next &mdash; last'
          '<script src="x.js"/>!</body></html>',
        );
        expect(
          parseContent(latin).body!.text.replaceAll(RegExp(r'\s+'), ' '),
          startsWith('Café noir'),
        );
        final t = read(
          epubOf({
            'a.xhtml': page(
              'Loose&nbsp;text<br/>here<p/>next<script src="x"/>!',
            ),
          }),
        );
        expect(spoken(t), ['Loose text here', 'next!']);
      },
    );

    group('an older encoding', () {
      Uint8List book(String encoding, List<int> text) => epubOf(
        {'a.xhtml': ''},
        outside: {
          'OEBPS/a.xhtml': [
            ...ascii.encode(
              '<?xml version="1.0" encoding="$encoding"?><html><body><p>',
            ),
            ...text,
            ...ascii.encode('</p></body></html>'),
          ],
        },
      );

      for (final (encoding, bytes, text) in [
        ('windows-1251', [0xC3, 0xEB, 0xE0, 0xE2, 0xE0], 'Глава'),
        ('CP1251', [0xC3, 0xEB, 0xE0, 0xE2, 0xE0], 'Глава'),
        ('koi8-r', [0xE7, 0xCC, 0xC1, 0xD7, 0xC1], 'Глава'),
        ('ISO-8859-2', [0xA3, 0xF3, 0x64, 0xBC], 'Łódź'),
        ('iso8859_15', [0xA4, 0x20, 0xBD, 0x75, 0x66], '€ œuf'),
        ('windows-1253', [0xC1, 0xE2, 0xE3], 'Αβγ'),
        // Said to be older, but UTF-8 all the same.
        ('windows-1251', utf8.encode('Глава'), 'Глава'),
        ('shift_jis', utf8.encode('第一章'), '第一章'),
      ]) {
        test('$encoding: $text', () {
          expect(spoken(read(book(encoding, bytes))), [text]);
        });
      }

      test('every table is whole', () {
        for (final t in encodingTables.values) {
          expect(t.length, 128);
        }
      });

      test('of thousands of characters: says so', () {
        final sjis = [0x91, 0xE6, 0x88, 0xEA, 0x8F, 0xCD];
        for (final encoding in ['shift_jis', 'GBK', 'euc-kr', 'big5']) {
          expect(
            () => read(book(encoding, sjis)),
            fails(EpubProblem.oldEncoding),
          );
        }
      });
    });
  });

  group('sentences', () {
    List<String> cut(String s, [String? l]) => [
      for (final (a, b) in bookSentences(s, language: l)) s.substring(a, b),
    ];
    test('names, initials and speech stay whole', () {
      expect(cut('Dr. J. Watson came. He sat.'), [
        'Dr. J. Watson came.',
        'He sat.',
      ]);
      expect(cut('"Go!" he said. "No." She left.'), [
        '"Go!" he said.',
        '"No."',
        'She left.',
      ]);
      expect(cut('See No. 5. So did I. Then… nothing.'), [
        'See No. 5.',
        'So did I.',
        'Then… nothing.',
      ]);
      expect(cut('Dhr. Jansen kwam. Hij zat.', 'nl'), hasLength(2));
      expect(cut('Am 3. Oktober kam er. Gut.', 'de'), hasLength(2));
    });

    // The same boundaries as the desktop's splitter (#274).
    test('German abbreviations with a space, Arabic, French guillemets', () {
      expect(
        cut('Er kauft Obst, z. B. Äpfel und Birnen. Dann geht er heim.', 'de'),
        ['Er kauft Obst, z. B. Äpfel und Birnen.', 'Dann geht er heim.'],
      );
      expect(
        cut('Wir trafen u. a. den Bürgermeister. Er war freundlich.', 'de'),
        ['Wir trafen u. a. den Bürgermeister.', 'Er war freundlich.'],
      );
      expect(cut('Das ist gut, d. h. wir gehen. Morgen kommt sie.', 'de'), [
        'Das ist gut, d. h. wir gehen.',
        'Morgen kommt sie.',
      ]);
      expect(cut('Sie kam z. T. zu spät. Er nicht.', 'de'), hasLength(2));
      expect(cut('هل أنت بخير؟ نعم، أنا بخير.', 'ar'), [
        'هل أنت بخير؟',
        'نعم، أنا بخير.',
      ]);
      expect(cut('ما اسمك؟ اسمي أحمد.', 'ar'), ['ما اسمك؟', 'اسمي أحمد.']);
      expect(cut('Il a dit : « Je viens demain. » Puis il est parti.', 'fr'), [
        'Il a dit : « Je viens demain. »',
        'Puis il est parti.',
      ]);
      expect(cut('« Tu viens ? » demanda-t-il. Elle ne répondit pas.', 'fr'), [
        '« Tu viens ? » demanda-t-il.',
        'Elle ne répondit pas.',
      ]);
      expect(cut('Elle cria : « Au secours ! » Personne ne vint.', 'fr'), [
        'Elle cria : « Au secours ! »',
        'Personne ne vint.',
      ]);
      // With the no-break spaces French typesetting puts inside them.
      expect(
        cut(
          'Il a dit\u00a0: «\u00a0Je viens demain.\u00a0» Puis il est parti.',
          'fr',
        ),
        [
          'Il a dit\u00a0: «\u00a0Je viens demain.\u00a0»',
          'Puis il est parti.',
        ],
      );
      expect(
        cut(
          'Tu viens\u202f? Oui\u202f! «\u202fBien.\u202f»\u00a0Il part.',
          'fr',
        ),
        ['Tu viens\u202f?', 'Oui\u202f!', '«\u202fBien.\u202f»', 'Il part.'],
      );
    });
  });

  group('files that are refused', () {
    test('copy-protected', () {
      Uint8List withEncryption(String algorithm, String file) => epubOf(
        {'a.xhtml': page('<p>Hi.</p>')},
        outside: {
          'META-INF/encryption.xml': utf8.encode(
            '<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container"'
            ' xmlns:enc="http://www.w3.org/2001/04/xmlenc#"><enc:EncryptedData>'
            '<enc:EncryptionMethod Algorithm="$algorithm"/><enc:CipherData>'
            '<enc:CipherReference URI="$file"/></enc:CipherData>'
            '</enc:EncryptedData></encryption>',
          ),
        },
      );
      expect(
        () => read(
          withEncryption(
            'http://www.w3.org/2001/04/xmlenc#aes128-cbc',
            'OEBPS/a.xhtml',
          ),
        ),
        fails(EpubProblem.protected),
      );
      // Scrambled fonts are no DRM.
      expect(
        read(
          withEncryption('http://www.idpf.org/2008/embedding', 'f.otf'),
        ).words,
        1,
      );
    });

    test('no zip, cut short, garbage inside, no text', () {
      expect(
        () => read(utf8.encode('Just text. ' * 9)),
        fails(EpubProblem.notEpub),
      );
      final good = smallBook();
      for (final n in [40, good.length ~/ 2, good.length - 30]) {
        expect(
          () => read(Uint8List.sublistView(good, 0, n)),
          fails(EpubProblem.damaged),
          reason: '$n bytes',
        );
      }
      expect(
        () => read(epubOf({'a.xhtml': page('<p> </p>')})),
        fails(EpubProblem.noText),
      );
      expect(
        () => read(zipOf({'readme.txt': utf8.encode('hello')})),
        fails(EpubProblem.notEpub),
      );
    });

    test('any flipped byte: read or refused, never anything else', () {
      final good = smallBook();
      final into = Directory('${tmp.path}/out')..createSync();
      for (var i = 0; i < good.length; i += 7) {
        final bad = Uint8List.fromList(good)..[i] ^= 0xFF;
        final f = File('${tmp.path}/bad.epub')..writeAsBytesSync(bad);
        try {
          importEpubHere(f.path, into.path);
        } on EpubProblem {
          // fine
        }
      }
    });

    test('a zip bomb stops at the limit, whatever its header says', () {
      final bomb = Uint8List(20 << 20); // 20 MB of zeros in a page
      for (final claimed in [20 << 20, 1000]) {
        final epub = epubOf(
          {'a.xhtml': page('<p>Hi.</p>')},
          files: {'b.xhtml': bomb},
          claim: {'OEBPS/b.xhtml': claimed},
        );
        final f = File('${tmp.path}/bomb.epub')..writeAsBytesSync(epub);
        final zip = ZipFile.open(f);
        addTearDown(zip.close);
        expect(
          () => zip.read('OEBPS/b.xhtml', limit: 16 << 20),
          fails(EpubProblem.tooBig),
        );
      }
    });

    test('deeply nested pages do not crash', () {
      final t = read(
        epubOf({'a.xhtml': page('<p>Hi.</p>${'<div>' * 3000}deep')}),
      );
      expect(spoken(t).first, 'Hi.');
    });
  });

  test('a book that gets no further is given up on', () async {
    final f = File('${tmp.path}/slow.epub')
      ..writeAsBytesSync(epubOf({'a.xhtml': page('<div>' * 60000)}));
    final w = Stopwatch()..start();
    await expectLater(
      importEpub(f.path, tmp.path, patience: const Duration(milliseconds: 500)),
      fails(EpubProblem.tooBig),
    );
    expect(w.elapsed, lessThan(const Duration(seconds: 5)));
  });

  test('paths stay inside the book, and off the network', () {
    expect(resolveHref('a/b.html', '../c%20d.html#x'), ('c d.html', 'x'));
    for (final h in [
      'http://x.org/a.png',
      'data:image/png;base64,AA',
      'file:///etc/passwd',
      '/etc/passwd',
      '../../etc/passwd',
      '%2e%2e/%2e%2e/x',
      r'..\x',
      '',
    ]) {
      expect(resolveHref('a/b.html', h), isNull, reason: h);
    }
  });

  test('sizes of pictures', () {
    expect(imageInfo(Uint8List.fromList(png(300, 20))), (
      type: 'png',
      width: 300,
      height: 20,
    ));
    expect(
      imageInfo(
        Uint8List.fromList([
          0xFF, 0xD8, 0xFF, 0xE0, 0, 4, 1, 2, //
          0xFF, 0xC0, 0, 17, 8, 1, 0, 2, 0,
          ...List.filled(20, 0),
        ]),
      ),
      (type: 'jpg', width: 512, height: 256),
    );
    expect(imageInfo(utf8.encode('<svg xmlns="...">${' ' * 40}')), isNull);
  });

  test("the desktop's sample books read as they do there", () {
    for (final (name, chapters) in [
      ('outline', 3),
      ('outline-notoc', 3),
      ('outline-images', 3),
    ]) {
      final t = read(File('../../samples/$name.epub').readAsBytesSync());
      expect(titles(t), hasLength(chapters), reason: name);
      expect(titles(t).first, 'Chapter One: The Discovery');
      expect(skipped(t).first, startsWith('Copyright'));
    }
  });
}
