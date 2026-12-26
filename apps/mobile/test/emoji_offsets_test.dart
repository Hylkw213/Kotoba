// Offsets after an emoji (#272): the desktop counts code points, Dart
// strings UTF-16 units. The highlight, the sentence ranges and the italics
// must land on the same words either way.
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/epub/epub_package.dart';
import 'package:kotoba_companion/epub/epub_text.dart';
import 'package:kotoba_companion/epub/zip_file.dart';
import 'package:kotoba_companion/player/logic/read_along.dart';
import 'package:kotoba_companion/player/logic/timeline_map.dart';
import 'package:kotoba_companion/protocol/book_text.dart';
import 'package:kotoba_companion/protocol/code_points.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/protocol/text_models.dart';

import 'support/epub_builder.dart';

// Two emoji (two UTF-16 units each) before the sentences.
const _text = '\u{1F407}\u{1F570} Late again. Run fast.';
const _s0 = '\u{1F407}\u{1F570} Late again.';
const _s1 = 'Run fast.';

/// Code points of [part] in [_text], as the desktop gives them.
(int, int) _cp(String part) {
  final u = _text.indexOf(part);
  final cp = CodePoints(_text);
  return (cp.point(u), cp.point(u + part.length));
}

TextChunk _chunk({int at = 500, bool oldPhoneImport = false}) => TextChunk(
  id: 'c1',
  index: 0,
  text: _text,
  sentenceIds: const ['b0:s0', 'b0:s1'],
  charStart: at,
  charEnd: at + (oldPhoneImport ? _text.length : _text.runes.length),
);

String _at(String text, int a, int b) => text.substring(a, b);

void main() {
  test('CodePoints maps both ways across surrogate pairs', () {
    final cp = CodePoints(_text);
    expect(cp.length, _text.runes.length);
    expect(cp.unit(0), 0);
    expect(cp.unit(1), 2);
    expect(cp.unit(2), 4);
    expect(cp.point(4), 2);
    expect(cp.point(3), 1); // inside the second emoji
    expect(cp.unit(999), _text.length); // clamped
    final plain = CodePoints('no emoji');
    expect(plain.unit(3), 3);
    expect(plain.point(3), 3);
  });

  test(
    "the desktop's sentence ranges land on the right words after an emoji",
    () {
      final (a0, b0) = _cp(_s0);
      final (a1, b1) = _cp(_s1);
      final book = BookText(
        sentences: {
          'b0:s0': SentenceRange(500 + a0, 500 + b0),
          'b0:s1': SentenceRange(500 + a1, 500 + b1),
        },
      );
      final spans = exactSpans(_chunk(), book)!;
      expect([for (final s in spans) _at(_text, s.start, s.end)], [_s0, _s1]);
    },
  );

  test(
    "a copy saved by an older phone import (UTF-16 offsets) still reads right",
    () {
      final u = _text.indexOf(_s1);
      final book = BookText(
        sentences: {
          'b0:s0': SentenceRange(0, _s0.length),
          'b0:s1': SentenceRange(u, u + _s1.length),
        },
      );
      final spans = exactSpans(_chunk(at: 0, oldPhoneImport: true), book)!;
      expect([for (final s in spans) _at(_text, s.start, s.end)], [_s0, _s1]);
    },
  );

  test(
    'the spoken word is highlighted where it is, not one per emoji later',
    () {
      final (a0, b0) = _cp(_s0);
      final (a1, b1) = _cp(_s1);
      final book = BookText(
        sentences: {
          'b0:s0': SentenceRange(500 + a0, 500 + b0),
          'b0:s1': SentenceRange(500 + a1, 500 + b1),
        },
      );
      final idx = ReadAlongIndex([_chunk()], book: book);
      final map = TimelineMap(
        const Timeline(
          exportId: 'e',
          docId: 'd',
          durationMs: 4000,
          chapters: [],
          segments: [TimelineSegment('c1', 'b0:s0', 0, 4000)],
        ),
      );
      // Word timings as the desktop sends them: chunk-relative code points.
      final (lateA, lateB) = _cp('Late');
      final (runA, runB) = _cp('Run');
      final words = [
        ChunkWord(0.0, 1.0, lateA, lateB),
        ChunkWord(2.0, 3.0, runA, runB),
      ];
      var p = idx.locate(map, 500, words: words)!;
      expect(_at(_text, p.word!.start, p.word!.end), 'Late');
      expect(p.sentence, 0);
      p = idx.locate(map, 2500, words: words)!;
      expect(_at(_text, p.word!.start, p.word!.end), 'Run');
      expect(p.sentence, 1);
      // Tapping the second sentence seeks to its first word.
      expect(idx.seekMs(map, 0, 1, words: words), 2000);
      // Reading from a tapped word starts at it, wherever its sentence does.
      final late = _text.indexOf('Late'), run = _text.indexOf('Run');
      expect(idx.seekMs(map, 0, 0, words: words, at: late), 0);
      expect(idx.seekMs(map, 0, 0, words: words, at: run + 1), 2000);
    },
  );

  group('a book read in on the phone', () {
    late Directory tmp;
    setUp(() => tmp = Directory.systemTemp.createTempSync('emoji'));
    tearDown(() => tmp.deleteSync(recursive: true));

    EpubText read(Uint8List epub) {
      final f = File('${tmp.path}/b.epub')..writeAsBytesSync(epub);
      final zip = ZipFile.open(f);
      try {
        return readEpubText(EpubPackage(zip), saveImage: (_, _) => null);
      } finally {
        zip.close();
      }
    }

    test(
      'counts code points like the desktop, so italics and sentences line up',
      () {
        final t = read(
          epubOf({
            'a.html': page(
              '<h1>\u{1F407} One</h1>'
              '<p>\u{1F407}\u{1F570} Late again. Run <i>fast</i>.</p>',
            ),
          }),
        );
        final c = t.chunks.firstWhere((c) => c.text.contains('Run'));
        // After "🐇 One" and the blank line: code points, not UTF-16 units.
        expect(c.charStart, '\u{1F407} One\n\n'.runes.length);
        expect(c.charEnd - c.charStart, c.text.runes.length);
        expect(
          [for (final s in exactSpans(c, t.book)!) _at(c.text, s.start, s.end)],
          ['\u{1F407}\u{1F570} Late again.', 'Run fast.'],
        );
        final s = styledSpans(c, t.book.emphasis).single;
        expect(_at(c.text, s.start, s.end), 'fast');
        expect(s.italic, isTrue);
      },
    );
  });
}
