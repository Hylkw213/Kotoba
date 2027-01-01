import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/player/logic/read_along.dart';
import 'package:kotoba_companion/player/read_along_view.dart'
    show HighlightPainter;
import 'package:kotoba_companion/player/logic/timeline_map.dart';
import 'package:kotoba_companion/player/player_controller.dart';
import 'package:kotoba_companion/player/player_screen.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/player/read_along_model.dart';
import 'package:kotoba_companion/player/text_source.dart';
import 'package:kotoba_companion/protocol/book_text.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/protocol/text_models.dart';
import 'package:kotoba_companion/storage/download.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'player_test.dart' show FakeBackend;

const _tl = Timeline(
  exportId: 'e1',
  docId: 'd1',
  durationMs: 30000,
  chapters: [],
  segments: [
    TimelineSegment('c1', 's1', 0, 4000),
    TimelineSegment('c2', 's3', 5000, 9000),
    TimelineSegment('c4', 's5', 12000, 18000),
  ],
);

final _chunks = [
  const TextChunk(id: 'c1', index: 0, text: 'Call me Ishmael. Some years ago.'),
  const TextChunk(id: 'c2', index: 1, text: 'Never mind how long precisely.'),
  const TextChunk(id: 'c3', index: 2, text: 'Skipped chunk.'),
  TextChunk(
    id: 'c4',
    index: 3,
    text: 'Chapter end. ${'And on and on it goes. ' * 40}',
    isHeading: true,
  ),
];

void main() {
  group('exact sentence ranges (text.json)', () {
    // "U.S." fools the regex splitter: it ends a sentence after "the U.S."
    const text =
        'Citizens of the U.S. contested the ruling. They won in 1990. '
        'A third sentence continues';
    const s0 = 'Citizens of the U.S. contested the ruling.';
    const s1 = 'They won in 1990.';
    final book = BookText(
      sentences: {
        // Document offsets: the chunk starts at 1000.
        'b1:s0': SentenceRange(1000, 1000 + s0.length),
        'b1:s1': SentenceRange(1000 + s0.length + 1, 1000 + 61 - 1),
        'b1:s2': SentenceRange(1061, 1000 + text.length + 500), // runs on
      },
    );
    final chunk = TextChunk(
      id: 'c',
      index: 0,
      text: text,
      sentenceIds: const ['b1:s0', 'b1:s1', 'b1:s2'],
      charStart: 1000,
      charEnd: 1000 + text.length,
    );

    test('the regex splitter breaks at "U.S."', () {
      final r = splitSentences(text);
      expect(
        text.substring(r.first.start, r.first.end),
        'Citizens of the U.S.',
      );
    });

    test('desktop ranges keep "U.S." sentences whole', () {
      final spans = exactSpans(chunk, book)!;
      expect(spans, hasLength(3));
      expect(text.substring(spans[0].start, spans[0].end), s0);
      expect(text.substring(spans[1].start, spans[1].end), s1);
      // A range running past the chunk is clamped to its end.
      expect(
        text.substring(spans[2].start, spans[2].end),
        'A third sentence continues',
      );
      final e = ReadEntry(chunk, book: book);
      expect(e.sentences.length, 3);
    });

    test('falls back to the regex split without text.json or on gaps', () {
      expect(exactSpans(chunk, null), isNull);
      expect(exactSpans(chunk, const BookText()), isNull);
      final old = TextChunk(id: 'c', index: 0, text: text);
      List<List<int>> pairs(List<SentenceSpan> l) => [
        for (final x in l) [x.start, x.end],
      ];
      expect(
        pairs(ReadEntry(old, book: book).sentences),
        pairs(splitSentences(text)),
      );
      expect(pairs(ReadEntry(chunk).sentences), pairs(splitSentences(text)));
    });

    test('BookText parses text.json and round-trips its slim form', () {
      final b = BookText.fromTextJson({
        'chapters': [
          {'id': 'ch-0', 'title': 'Cover', 'level': 1, 'block_ids': []},
          {
            'id': 'ch-1',
            'title': ' One ',
            'level': 1,
            'block_ids': ['b0'],
          },
        ],
        'blocks': [
          {
            'id': 'b0',
            'sentences': [
              {'id': 'b0:s0', 'char_start': 5, 'char_end': 20},
            ],
          },
        ],
      });
      expect(b.chapters.map((c) => c.hasContent), [false, true]);
      expect(b.chapters[1].title, 'One');
      final r = BookText.fromJson(b.toJson());
      expect(r.sentences['b0:s0']!.end, 20);
      expect(r.chapters.first.hasContent, isFalse);
    });

    test(
      'the model upgrades to exact ranges when text.json is there',
      () async {
        final src = _FakeText([chunk])..book = book;
        final m = ReadAlongModel(src);
        await m.load(null);
        expect(m.index!.entries.first.sentences.length, 3);
        expect(
          text.substring(
            m.index!.entries.first.sentences[0].start,
            m.index!.entries.first.sentences[0].end,
          ),
          s0,
        );
      },
    );
  });

  group('splitSentences', () {
    test('splits on terminators and keeps trailing quotes', () {
      const t = 'He said "Go." Then left! Really? Yes';
      final s = splitSentences(t);
      expect(
        [for (final x in s) t.substring(x.start, x.end)],
        ['He said "Go."', 'Then left!', 'Really?', 'Yes'],
      );
    });
    test('empty and whitespace-only text has no sentences', () {
      expect(splitSentences(''), isEmpty);
      expect(splitSentences('   \n '), isEmpty);
    });
    test('a decimal point does not end a sentence', () {
      expect(splitSentences('Pi is 3.14 roughly.'), hasLength(1));
    });
  });

  group('ReadAlongIndex', () {
    final map = TimelineMap(_tl);
    final idx = ReadAlongIndex(_chunks, onlyIds: {'c1', 'c2', 'c4'});

    test('only timeline chunks are shown, in order', () {
      expect([for (final e in idx.entries) e.id], ['c1', 'c2', 'c4']);
      expect(ReadAlongIndex(_chunks).entries, hasLength(4));
    });

    test('locates the sentence proportionally without word timings', () {
      var p = idx.locate(map, 500)!;
      expect((p.entry, p.sentence, p.word), (0, 0, null));
      p = idx.locate(map, 3500)!; // late in c1: second sentence
      expect((p.entry, p.sentence), (0, 1));
      p = idx.locate(map, 5100)!;
      expect((p.entry, p.sentence), (1, 0));
    });

    test('a gap belongs to the next chunk', () {
      expect(idx.locate(map, 10000)!.entry, 2);
    });

    test('word timings pick the word and sentence', () {
      const words = [
        ChunkWord(0, 0.5, 0, 4),
        ChunkWord(0.5, 1.0, 5, 7),
        ChunkWord(1.0, 2.0, 8, 15),
        ChunkWord(2.0, 3.0, 17, 21),
      ];
      var p = idx.locate(map, 1200, words: words)!;
      expect(p.word, (start: 8, end: 15));
      expect(p.sentence, 0);
      p = idx.locate(map, 2500, words: words)!;
      expect(p.word, (start: 17, end: 21));
      expect(p.sentence, 1);
    });

    test('null without a map or for a chunk with no text', () {
      expect(idx.locate(null, 0), isNull);
      final few = ReadAlongIndex(_chunks, onlyIds: {'c2'});
      expect(few.locate(map, 500), isNull); // c1 is not shown
    });

    test(
      'seekMs: sentence 0 is the segment start, later ones proportional',
      () {
        expect(idx.seekMs(map, 0, 0), 0);
        final ms = idx.seekMs(map, 0, 1)!;
        expect(ms, inInclusiveRange(1800, 2400)); // 16/32 of 4000
        expect(idx.seekMs(map, 1, 0), 5000);
        expect(idx.seekMs(map, 0, 5), isNull);
        expect(idx.seekMs(null, 0, 0), isNull);
      },
    );

    test('seekMs uses word timings when known', () {
      const words = [ChunkWord(0, 1, 0, 4), ChunkWord(2.5, 3, 17, 21)];
      expect(idx.seekMs(map, 0, 1, words: words), 2500);
    });
  });

  test('wordWindow covers the current chunk and the next', () {
    expect(wordWindow(0, 5), [0, 1]);
    expect(wordWindow(4, 5), [4]);
    expect(wordWindow(2, 5, ahead: 2), [2, 3, 4]);
    expect(wordWindow(-1, 5), [0]);
  });

  test('ChunkWord.listFromJson reads the timing json', () {
    final w = ChunkWord.listFromJson({
      'words': [
        {'w': 'Hi', 's': 0.1, 'e': 0.4, 'char_start': 0, 'char_end': 2},
        {'w': 'bad'},
      ],
    });
    expect(w, hasLength(1));
    expect(w.first.startS, 0.1);
    expect(w.first.charEnd, 2);
  });

  group('player text view', () {
    Future<(PlayerController, FakeBackend, _FakeText)> open(
      WidgetTester tester, {
      bool fail = false,
      double heightPx = 2400,
      Map<String, List<ChunkWord>> words = const {},
    }) async {
      SharedPreferences.setMockInitialValues({});
      final store = PlayerStore(await SharedPreferences.getInstance());
      final b = FakeBackend()..duration = const Duration(seconds: 30);
      final text = _FakeText(_chunks, fail: fail)..words.addAll(words);
      final c = PlayerController(
        download: Download(
          exportId: 'e1',
          docId: 'd1',
          docTitle: 'Moby Dick',
          format: 'm4b',
          filename: 'm.m4b',
          path: '/nonexistent/m.m4b',
          sizeBytes: 1,
          downloadedAt: DateTime(2026),
        ),
        backend: b,
        store: store,
        timeline: _tl,
        textSource: text,
      );
      addTearDown(c.close);
      await c.init();
      // 1080x2400 @ 2.8125 dpr: the Galaxy A72
      tester.view.physicalSize = Size(1080, heightPx);
      tester.view.devicePixelRatio = 2.8125;
      addTearDown(tester.view.reset);
      await tester.pumpWidget(MaterialApp(home: PlayerScreen(controller: c)));
      await tester.pump();
      await tester.pump();
      return (c, b, text);
    }

    testWidgets('shows only the exported chunks, highlights the current', (
      tester,
    ) async {
      final (c, b, _) = await open(tester);
      expect(find.textContaining('Call me Ishmael.'), findsOneWidget);
      expect(find.textContaining('Never mind'), findsOneWidget);
      expect(find.textContaining('Skipped chunk'), findsNothing);
      expect(find.byKey(const Key('back-to-current')), findsNothing);
      expect(tester.takeException(), isNull);

      b.emitPosition(3500);
      await tester.pump();
      await tester.pump();
      // The highlight is painted as rounded per-line rects behind the text
      // (not as a text background): the one rect per line of the sentence.
      final hl = tester.widget<CustomPaint>(
        find.byKey(const Key('sentence-highlight')),
      );
      final painter = hl.painter! as HighlightPainter;
      expect(painter.sentence, isNotEmpty);
      expect(painter.sentence.first.height, greaterThan(10));
      expect(painter.word, isEmpty); // no word timings in this test
      expect(c.positionMs, 3500);
    });

    testWidgets('reading along while it plays keeps the screen on', (
      tester,
    ) async {
      final calls = <bool>[];
      const channel = MethodChannel('app.kotoba.companion/platform');
      tester.binding.defaultBinaryMessenger.setMockMethodCallHandler(channel, (
        m,
      ) async {
        if (m.method == 'keepScreenOn') {
          calls.add((m.arguments as Map)['on'] as bool);
        }
        return null;
      });
      addTearDown(
        () => tester.binding.defaultBinaryMessenger.setMockMethodCallHandler(
          channel,
          null,
        ),
      );
      final (c, _, _) = await open(tester);
      expect(calls, isEmpty); // paused: the phone's own timeout
      await c.play();
      await tester.pump();
      expect(calls, [true]);
      // Text hidden: it may sleep; shown again: on again.
      await toggleText(tester);
      expect(calls, [true, false]);
      await toggleText(tester);
      expect(calls, [true, false, true]);
      await c.pause();
      await tester.pump();
      expect(calls, [true, false, true, false]);
      await c.play();
      await tester.pump();
      expect(calls.last, isTrue);
      // 15 minutes without a touch (asleep with the book on): it may sleep.
      await tester.pump(PlayerScreen.keepScreenOnFor);
      expect(calls.last, isFalse);
      // A touch (a scroll through the text) keeps it on for 15 more.
      await tester.drag(
        find.textContaining('Call me Ishmael.'),
        const Offset(0, -40),
      );
      await tester.pump();
      expect(calls.last, isTrue);
      await tester.pump(const Duration(minutes: 14));
      expect(calls.last, isTrue);
      await tester.pump(const Duration(minutes: 1));
      expect(calls.last, isFalse);
      await toggleText(tester);
      await toggleText(tester);
      expect(calls.last, isTrue);
      // Leaving the player lets it sleep.
      await tester.pumpWidget(const SizedBox());
      expect(calls.last, isFalse);
      await c.pause(); // stops the controller's periodic position save
      await tester.pump(const Duration(seconds: 1));
    });

    testWidgets('tapping a sentence seeks there', (tester) async {
      final (c, b, _) = await open(tester);
      await tester.tapAt(
        tester.getTopLeft(find.textContaining('Never mind')) +
            const Offset(10, 10),
      );
      await tester.pump();
      expect(b.position, const Duration(milliseconds: 5000));
      expect(c.positionMs, 5000);
    });

    testWidgets('scrolling away stops following; Back to current resumes', (
      tester,
    ) async {
      final (c, b, _) = await open(tester, heightPx: 2400);
      await c.play();
      await c.pause();
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('back-to-current')), findsNothing);
      await tester.drag(
        find.byKey(const Key('read-along-list')),
        const Offset(0, -40),
      );
      // (the header may shrink as the text scrolls: let that settle first)
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('back-to-current')), findsOneWidget);

      // Playback moves on; the view does not yank the list back.
      final before = tester.getTopLeft(find.textContaining('Chapter end')).dy;
      b.emitPosition(13000);
      await tester.pumpAndSettle();
      expect(tester.getTopLeft(find.textContaining('Chapter end')).dy, before);
      expect(find.byKey(const Key('back-to-current')), findsOneWidget);

      await tester.tap(find.byKey(const Key('back-to-current')));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('back-to-current')), findsNothing);
    });

    testWidgets('only reading: no Back to current until the book plays', (
      tester,
    ) async {
      final (c, _, _) = await open(tester, heightPx: 2400);
      await tester.drag(
        find.byKey(const Key('read-along-list')),
        const Offset(0, -40),
      );
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('back-to-current')), findsNothing);
      expect(find.byKey(const Key('back-to-current-small')), findsNothing);

      // Played after all, somewhere else than where the text is.
      await c.play();
      await c.pause();
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('back-to-current')), findsOneWidget);
    });

    testWidgets('only reading: the text goes to a chapter that is picked', (
      tester,
    ) async {
      final (c, _, _) = await open(tester, heightPx: 1500);
      final list = find.byKey(const Key('read-along-list'));
      double at() => tester
          .state<ScrollableState>(
            find.descendant(of: list, matching: find.byType(Scrollable)).first,
          )
          .position
          .pixels;
      await tester.drag(list, const Offset(0, -2000));
      await tester.pumpAndSettle();
      final away = at();
      expect(away, greaterThan(0));
      await c.seekTo(0);
      await tester.pumpAndSettle();
      expect(at(), lessThan(away));
      expect(find.byKey(const Key('back-to-current')), findsNothing);
    });

    testWidgets('Back to current fits a narrow phone with large text', (
      tester,
    ) async {
      final (c, _, _) = await open(tester, heightPx: 2400);
      tester.view.physicalSize = const Size(900, 2000); // 320 wide
      tester.platformDispatcher.textScaleFactorTestValue = 2;
      addTearDown(tester.platformDispatcher.clearTextScaleFactorTestValue);
      await c.play();
      await c.pause();
      await tester.pumpAndSettle();
      tester.takeException(); // only what the button's row does counts
      await tester.drag(
        find.byKey(const Key('read-along-list')),
        const Offset(0, -40),
      );
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('back-to-current')), findsOneWidget);
      expect(tester.takeException(), isNull);
    });

    testWidgets('Back to current can be put away, and is still there, small', (
      tester,
    ) async {
      final (c, b, _) = await open(tester, heightPx: 2400);
      await c.play();
      await c.pause();
      await tester.pumpAndSettle();
      Future<void> scroll() async {
        await tester.drag(
          find.byKey(const Key('read-along-list')),
          const Offset(0, -40),
        );
        await tester.pumpAndSettle();
      }

      const big = Key('back-to-current');
      const small = Key('back-to-current-small');
      await scroll();
      expect(find.byKey(small), findsNothing);
      final hide = tester.getCenter(
        find.byKey(const Key('back-to-current-hide')),
      );
      await tester.tapAt(hide);
      await tester.pumpAndSettle();
      expect(find.byKey(big), findsNothing);
      expect(find.byKey(small), findsOneWidget);
      expect(tester.getRect(find.byKey(small)).contains(hide), isFalse);

      // Reading on, also while the voice goes on, leaves it small.
      await scroll();
      b.emitPosition(13000);
      await tester.pumpAndSettle();
      expect(find.byKey(big), findsNothing);

      // It was a slip: the small one goes back all the same.
      await tester.tap(find.byKey(small));
      await tester.pumpAndSettle();
      expect(find.byKey(small), findsNothing);
      expect(find.byKey(big), findsNothing);

      // The next time it is the whole button again.
      await scroll();
      expect(find.byKey(big), findsOneWidget);
      expect(find.byKey(small), findsNothing);
    });

    testWidgets('offline with no saved text: polite message, player works', (
      tester,
    ) async {
      final (c, b, text) = await open(tester, fail: true);
      expect(find.byKey(const Key('text-unavailable')), findsOneWidget);
      await tester.tap(find.byKey(const Key('play-pause')));
      await tester.pump();
      expect(b.playing, isTrue);
      await tester.tap(find.byKey(const Key('play-pause')));
      await tester.pump();

      text.fail = false; // the connection is back
      await tester.tap(find.byKey(const Key('text-retry')));
      await tester.pump();
      await tester.pump();
      expect(find.textContaining('Call me Ishmael.'), findsOneWidget);
      expect(c.readAlong!.status.name, 'ready');
    });

    testWidgets('word timings highlight the spoken word', (tester) async {
      final (_, b, _) = await open(
        tester,
        words: const {
          'c1': [
            ChunkWord(0, 1, 0, 4),
            ChunkWord(1, 2, 5, 7),
            ChunkWord(2, 3, 8, 15),
          ],
        },
      );
      b.emitPosition(100);
      await tester.pump();
      await tester.pump(); // prefetch lands
      await tester.pump();
      final painter =
          tester
                  .widget<CustomPaint>(
                    find.byKey(const Key('sentence-highlight')),
                  )
                  .painter!
              as HighlightPainter;
      // One rect for the word "Call", at the start of the line and narrower
      // than the sentence behind it.
      expect(painter.word, hasLength(1));
      expect(painter.word.first.left, lessThan(2));
      expect(painter.word.first.width, lessThan(painter.sentence.first.width));
    });
  });
}

class _FakeText implements TextSource {
  _FakeText(this.chunks, {this.fail = false});
  final List<TextChunk> chunks;
  bool fail;
  final words = <String, List<ChunkWord>>{};

  @override
  Future<List<TextChunk>> loadChunks() async {
    if (fail) throw TextUnavailable();
    return chunks;
  }

  @override
  Future<List<ChunkWord>?> loadWords(String chunkId) async => words[chunkId];

  BookText? book;
  @override
  Future<BookText?> loadBookText() async => book;
}

/// Show/Hide text lives in the player's overflow menu.
Future<void> toggleText(WidgetTester tester) async {
  await tester.tap(find.byKey(const Key('more')));
  await tester.pump();
  await tester.pump(const Duration(milliseconds: 400));
  await tester.tap(find.byKey(const Key('read-along-toggle')));
  await tester.pump();
  await tester.pump(const Duration(milliseconds: 400));
}
