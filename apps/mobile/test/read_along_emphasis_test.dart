// Italics and bold in the read-along view (#105).
import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart' show RenderParagraph;
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/player/logic/read_along.dart';
import 'package:kotoba_companion/player/player_controller.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/player/read_along_view.dart';
import 'package:kotoba_companion/player/text_source.dart';
import 'package:kotoba_companion/protocol/book_text.dart';
import 'package:kotoba_companion/protocol/book_text_loader.dart';
import 'package:kotoba_companion/protocol/kotoba_api.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/protocol/text_models.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/state/download_manager.dart';
import 'package:kotoba_companion/storage/chunk_store.dart';
import 'package:kotoba_companion/storage/download.dart';
import 'package:kotoba_companion/storage/stores.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'chunk_download_test.dart' show FakeDesktop, ch, cid, until;
import 'player_test.dart' show FakeBackend;

/// A text.json of one paragraph per entry of [blocks] (text, emphasis), one
/// sentence each, two characters apart.
Map<String, dynamic> textJson(
  List<(String, List<Map<String, Object>>)> blocks,
) {
  var at = 0;
  final out = <Map<String, dynamic>>[];
  for (final (text, emphasis) in blocks) {
    final end = at + text.runes.length;
    out.add({
      'id': 'b${out.length}',
      'kind': 'paragraph',
      'text': text,
      'char_start': at,
      'char_end': end,
      'emphasis': emphasis,
      'sentences': [
        {'id': 'b${out.length}:s0', 'char_start': at, 'char_end': end},
      ],
    });
    at = end + 2;
  }
  return {
    'chapters': [
      {
        'id': 'c',
        'title': 'One',
        'block_ids': ['b0'],
      },
    ],
    'blocks': out,
  };
}

Map<String, Object> em(int s, int e, [String style = 'italic']) => {
  'start': s,
  'end': e,
  'style': style,
};

/// Each styled part as "text/i", "text/b" or "text/ib".
List<String> marked(ReadEntry e) => [
  for (final s in e.styles)
    '${e.chunk.text.substring(s.start, s.end)}/'
        '${s.italic ? 'i' : ''}${s.bold ? 'b' : ''}',
];

TextChunk chunk(String text, int at, {String id = 'c1', int index = 0}) =>
    TextChunk(
      id: id,
      index: index,
      text: text,
      charStart: at,
      charEnd: at + text.runes.length,
    );

class _App extends AppState {
  _App(SharedPreferences p)
    : super(
        desktopStore: DesktopStore(p),
        credentialStore: MemoryCredentialStore(),
      );
  @override
  bool get isConnected => true;
  @override
  KotobaApi? get api => _api;
  final _api = _NoApi();
}

class _NoApi extends Fake implements KotobaApi {
  @override
  void close({bool force = true}) {}
}

/// A desktop that serves a book's text, in some version.
class _TextDesktop extends FakeDesktop {
  _TextDesktop(super.chunks, {super.ready});
  int? version = 1;
  Map<String, dynamic> json = textJson([]);
  List<TextChunk>? texts;
  int textCalls = 0;

  @override
  Future<DocSummary> getDoc(String docId) async {
    final d = await super.getDoc(docId);
    return DocSummary.fromJson({...d.toJson(), 'text_version': version});
  }

  @override
  Future<BookText> getBookText(String docId) async {
    textCalls++;
    return BookText.fromTextJson(json);
  }

  @override
  Future<List<TextChunk>> getTextChunks(String docId) async =>
      texts ?? await super.getTextChunks(docId);
}

void main() {
  group('placing', () {
    test('document offsets, across chunks, italic and bold at once', () {
      final b = BookText.fromTextJson(
        textJson([
          ('First.', []),
          (
            'It was the White Rabbit, trotting slowly back.',
            [em(11, 23), em(17, 32, 'bold')],
          ),
        ]),
      );
      final idx = ReadAlongIndex([
        chunk('First.', 0),
        chunk('It was the White Rabbit,', 8, id: 'c2', index: 1),
        chunk('trotting slowly back.', 33, id: 'c3', index: 2),
      ], book: b);
      expect(marked(idx.entries[0]), isEmpty);
      expect(marked(idx.entries[1]), ['White /i', 'Rabbit/ib', ',/b']);
      expect(marked(idx.entries[2]), ['trottin/b']);
    });

    test('offsets count code points, not UTF-16 units', () {
      const text = '\u{1F407}\u{1F407} Oh dear! \u{1F570} Late.';
      final b = BookText.fromTextJson(
        textJson([
          (text, [em(3, 5), em(12, 18, 'bold')]),
        ]),
      );
      final e = ReadAlongIndex([chunk(text, 0)], book: b).entries.single;
      expect(marked(e), ['Oh/i', '\u{1F570} Late/b']);
    });

    test('text that reads differently there is not marked', () {
      final b = BookText.fromTextJson(
        textJson([
          ('one two three', [em(4, 7)]),
        ]),
      );
      expect(
        marked(ReadAlongIndex([chunk('one two three', 0)], book: b).entries[0]),
        ['two/i'],
      );
      expect(
        ReadAlongIndex([
          chunk('a one two three', 0),
        ], book: b).entries[0].styles,
        isEmpty,
      );
    });

    test('bad ranges are dropped; the saved copy keeps the good ones', () {
      final b = BookText.fromTextJson(
        textJson([
          (
            'one two',
            [em(0, 3), em(3, 3), em(5, 99), em(-1, 2), em(0, 2, 'small')],
          ),
        ]),
      ).withVersion(7);
      final back = BookText.fromJson(
        jsonDecode(jsonEncode(b.toJson())) as Map<String, dynamic>,
      );
      expect(back.version, 7);
      expect(back.emphasis, hasLength(1));
      final e = back.emphasis.single;
      expect((e.start, e.end, e.text, e.bold), (0, 3, 'one', false));
    });
  });

  group('the saved copy', () {
    late Directory tmp;
    setUp(() => tmp = Directory.systemTemp.createTempSync('emph'));
    tearDown(() => tmp.deleteSync(recursive: true));

    final withItalic = textJson([
      ('one two', [em(4, 7)]),
    ]);
    final plain = textJson([('one two', [])]);

    BookTextLoader loader(_TextDesktop? d, {List<TextChunk>? shown}) =>
        BookTextLoader(
          api: () => d,
          docId: 'doc1',
          cachePath: '${tmp.path}/text.json',
          savedChunks: () async => shown,
        );

    /// What an older version of the app saved.
    void saveOld() => File('${tmp.path}/text.json').writeAsStringSync(
      jsonEncode(
        BookText.fromTextJson(plain).toJson()
          ..remove('emphasis')
          ..remove('version'),
      ),
    );

    test('an old copy is fetched again once, then works offline', () async {
      saveOld();
      expect((await loader(null).load())!.emphasis, isEmpty);
      final d = _TextDesktop([])..json = withItalic;
      expect((await loader(d).load())!.emphasis, hasLength(1));
      expect((await loader(d).load())!.emphasis, hasLength(1));
      expect(d.textCalls, 1);
      expect((await loader(null).load())!.emphasis, hasLength(1));
    });

    test('fetched again after a new extraction', () async {
      final d = _TextDesktop([])..json = plain;
      await loader(d).load();
      d
        ..json = withItalic
        ..version = 2;
      expect((await loader(d).load())!.emphasis, hasLength(1));
    });

    test('an older desktop (no version) is not asked over and over', () async {
      final d = _TextDesktop([])
        ..json = plain
        ..version = null;
      await loader(d).load();
      await loader(d).load();
      expect(d.textCalls, 1);
    });

    test('a newer text that differs does not replace the one that goes '
        'with the saved audio', () async {
      final d = _TextDesktop([])..json = plain;
      await loader(d).load();
      d
        ..json = textJson([('two one two', [])])
        ..version = 2
        ..texts = [chunk('two one two', 0)];
      final shown = [chunk('one two', 0)];
      final b = await loader(d, shown: shown).load();
      expect(b!.sentences['b0:s0']!.end, 7);
      await loader(d, shown: shown).load();
      expect(d.textCalls, 2); // and not asked again
    });
  });

  group('downloaded books', () {
    late Directory tmp;
    setUp(() => tmp = Directory.systemTemp.createTempSync('emph'));
    tearDown(() async {
      await Future<void>.delayed(const Duration(milliseconds: 50));
      tmp.deleteSync(recursive: true);
    });

    test('get the italics at the next library listing, audio kept', () async {
      SharedPreferences.setMockInitialValues({});
      final prefs = await SharedPreferences.getInstance();
      final app = _App(prefs);
      final d = _TextDesktop([ch(0), ch(1)], ready: {0, 1})
        ..texts = [
          chunk('one', 0, id: cid(0)),
          chunk('two', 5, id: cid(1), index: 1),
        ]
        ..json = textJson([('one', []), ('two', [])]);
      final dm = DownloadManager(
        prefs: prefs,
        baseDir: tmp,
        app: app,
        downloadApi: (_) => d,
      );
      final doc = await d.getDoc('doc1');
      await dm.startBook(doc);
      await until(() => dm.books['doc1']!.isComplete);
      await until(() => dm.books['doc1']!.textVersion == 1);
      // The first listing also saves a copy for the phone voice.
      await dm.noteLibrary([doc]);
      final calls = d.textCalls;
      await dm.noteLibrary([doc]);
      expect(d.textCalls, calls); // up to date

      d
        ..fetched.clear()
        ..version = 2
        ..json = textJson([
          ('one', []),
          ('two', [em(0, 3)]),
        ]);
      await dm.noteLibrary([await d.getDoc('doc1')]);
      await until(
        () =>
            dm.books['doc1']!.textVersion == 2 && dm.books['doc1']!.isComplete,
      );
      expect(d.fetched, isEmpty); // no audio again
      final saved = await BookTextLoader(
        api: () => null,
        docId: 'doc1',
        cachePath: ChunkStore(tmp).bookTextPath('doc1'),
      ).load();
      expect(saved!.emphasis.single.text, 'two');
      expect(prefs.getString('chunk_books'), contains('"text_version":2'));
      await dm.books['doc1']!.stop();
      dm.dispose();
      app.dispose();
    });
  });

  group('the view', () {
    // Italic starts in the middle of a word and of the second sentence.
    const text_ = 'Down she went. Curiouser and curiouser! cried Alice.';

    Future<(PlayerController, FakeBackend)> open(
      WidgetTester tester, {
      List<BookEmphasis> emphasis = const [],
      List<ChunkWord> words = const [],
      String text = text_,
      String? language,
    }) async {
      SharedPreferences.setMockInitialValues({});
      final backend = FakeBackend()..duration = const Duration(seconds: 10);
      final c = PlayerController(
        knownDoc: DocSummary(
          id: 'd1',
          title: 'T',
          filename: 't.epub',
          format: 'epub',
          status: 'ready',
          hasCover: false,
          language: language,
        ),
        download: Download(
          exportId: 'e1',
          docId: 'd1',
          docTitle: 'T',
          format: 'm4b',
          filename: 'm.m4b',
          path: '/nonexistent/m.m4b',
          sizeBytes: 1,
          downloadedAt: DateTime(2026),
        ),
        backend: backend,
        store: PlayerStore(await SharedPreferences.getInstance()),
        timeline: const Timeline(
          exportId: 'e1',
          docId: 'd1',
          durationMs: 10000,
          chapters: [],
          segments: [TimelineSegment('c1', 's1', 0, 10000)],
        ),
        textSource: _Text(
          [chunk(text, 0)],
          BookText(emphasis: emphasis),
          words,
        ),
      );
      addTearDown(c.close);
      await c.init();
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(body: ReadAlongView(controller: c)),
        ),
      );
      await tester.pump();
      return (c, backend);
    }

    const text = text_;
    final curious = BookEmphasis(19, 28, text.substring(19, 28), bold: false);

    List<(String, TextStyle?)> pieces(WidgetTester tester) {
      final out = <(String, TextStyle?)>[];
      tester
          .widget<Text>(find.textContaining('Down she went'))
          .textSpan!
          .visitChildren((s) {
            if (s is TextSpan && s.text != null) out.add((s.text!, s.style));
            return true;
          });
      return out;
    }

    testWidgets('shows italics; the text itself is unchanged', (tester) async {
      await open(tester, emphasis: [curious]);
      final p = pieces(tester);
      expect(p.map((e) => e.$1).join(), text);
      expect(
        [
          for (final e in p)
            if (e.$2?.fontStyle == FontStyle.italic) e.$1,
        ],
        [curious.text],
      );
    });

    testWidgets('a book without ranges is drawn as before', (tester) async {
      await open(tester);
      expect(pieces(tester).map((e) => e.$1), [
        'Down she went.',
        ' ',
        'Curiouser and curiouser!',
        ' ',
        'cried Alice.',
      ]);
      expect(pieces(tester).every((e) => e.$2 == null), isTrue);
    });

    testWidgets('a tap on either side of the boundary is the same sentence', (
      tester,
    ) async {
      final (c, _) = await open(tester, emphasis: [curious]);
      final want = (text.indexOf('Curiouser') / text.length * 10000).round();
      for (final at in [16, 20, 35]) {
        await c.seekTo(0);
        await tester.pump();
        // The letter's own place, as the text is laid out.
        final rt = tester.renderObject(
          find.descendant(
            of: find.textContaining('Down she went'),
            matching: find.byType(RichText),
          ),
        );
        final box = (rt as dynamic)
            .getBoxesForSelection(
              TextSelection(baseOffset: at, extentOffset: at + 1),
            )
            .first;
        await tester.tapAt(
          (rt as RenderBox).localToGlobal((box.toRect() as Rect).center),
        );
        await tester.pump(const Duration(milliseconds: 100));
        expect(c.positionMs, closeTo(want, 1), reason: 'letter $at');
      }
    });

    testWidgets('a Hebrew book runs from right to left', (tester) async {
      const hebrew = 'זה הכלב. Hello there. הוא רץ!';
      final (_, b) = await open(
        tester,
        text: hebrew,
        language: 'he-IL',
        words: const [ChunkWord(0, 3, 0, 2), ChunkWord(3, 10, 3, 7)],
      );
      b.emitPosition(1000);
      for (var i = 0; i < 3; i++) {
        await tester.pump();
      }
      final rt = tester.renderObject<RenderParagraph>(
        find.descendant(
          of: find.textContaining('הכלב'),
          matching: find.byType(RichText),
        ),
      );
      Rect at(int i) => rt
          .getBoxesForSelection(
            TextSelection(baseOffset: i, extentOffset: i + 1),
          )
          .single
          .toRect();
      final end = at(hebrew.length - 1);
      expect(at(0).right, closeTo(rt.size.width, 1));
      expect(at(hebrew.indexOf('Hello')).right, lessThan(at(0).left));
      expect(end.right, lessThan(at(hebrew.length - 2).right));
      // The highlight is behind the words, not at the left of the page.
      final painter =
          tester
                  .widget<CustomPaint>(
                    find.byKey(const Key('sentence-highlight')),
                  )
                  .painter!
              as HighlightPainter;
      expect(painter.word.single.right, closeTo(rt.size.width, 1));
      expect(painter.sentence.first.right, closeTo(rt.size.width, 1));
    });

    testWidgets('sentence and word highlight are one shape per line', (
      tester,
    ) async {
      final (_, b) = await open(
        tester,
        emphasis: [curious],
        words: const [
          ChunkWord(0, 3, 0, 4),
          ChunkWord(3, 6, 15, 24), // "Curiouser": italic from its 5th letter
          ChunkWord(6, 10, 40, 45),
        ],
      );
      b.emitPosition(4000);
      await tester.pump();
      await tester.pump();
      await tester.pump();
      final painter =
          tester
                  .widget<CustomPaint>(
                    find.byKey(const Key('sentence-highlight')),
                  )
                  .painter!
              as HighlightPainter;
      expect(painter.word, hasLength(1));
      final tops = {for (final r in painter.sentence) r.top.round()};
      expect(painter.sentence, hasLength(tops.length));
    });
  });

  test('lineRects joins what is on one line only', () {
    expect(
      lineRects(const [
        Rect.fromLTRB(0, 0, 10, 20),
        Rect.fromLTRB(10, 1, 30, 21),
        Rect.fromLTRB(0, 24, 15, 44),
      ]),
      const [Rect.fromLTRB(0, 0, 30, 21), Rect.fromLTRB(0, 24, 15, 44)],
    );
  });
}

class _Text implements TextSource {
  _Text(this.chunks, this.book, this.words);
  final List<TextChunk> chunks;
  final BookText book;
  final List<ChunkWord> words;
  @override
  Future<List<TextChunk>> loadChunks() async => chunks;
  @override
  Future<List<ChunkWord>?> loadWords(String chunkId) async => words;
  @override
  Future<BookText?> loadBookText() async => book;
}
