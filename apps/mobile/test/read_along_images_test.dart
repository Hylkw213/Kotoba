import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/player/book_image.dart';
import 'package:kotoba_companion/player/logic/read_along.dart';
import 'package:kotoba_companion/player/logic/timeline_map.dart';
import 'package:kotoba_companion/player/player_controller.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/player/read_along_view.dart';
import 'package:kotoba_companion/player/text_source.dart';
import 'package:kotoba_companion/protocol/book_text.dart';
import 'package:kotoba_companion/protocol/bundle.dart';
import 'package:kotoba_companion/protocol/download_api.dart';
import 'package:kotoba_companion/state/chunk_downloader.dart'
    show saveBookImages;
import 'package:kotoba_companion/protocol/book_text_loader.dart';
import 'package:kotoba_companion/protocol/text_models.dart';
import 'package:kotoba_companion/storage/chunk_store.dart';
import 'package:kotoba_companion/storage/download.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'player_test.dart' show FakeBackend;

// A 1x1 PNG.
final _png = base64Decode(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==',
);

Map<String, dynamic> _textJson() => {
  'chapters': [
    {
      'id': 'ch-1',
      'title': 'One',
      'level': 1,
      'block_ids': ['b1'],
    },
  ],
  'blocks': [
    {
      'id': 'b1',
      'kind': 'paragraph',
      'text': 'First.',
      'char_start': 0,
      'char_end': 6,
      'sentences': [
        {'id': 'b1:s0', 'char_start': 0, 'char_end': 6},
      ],
    },
    {
      'id': 'b2',
      'kind': 'image',
      'text': '',
      'char_start': 10,
      'char_end': 10,
      'sentences': [],
      'image_path': 'images/871648790cc3f8b7.jpg',
      'alt': 'image',
      'width': 1600,
      'height': 800,
    },
    {
      'id': 'b3',
      'kind': 'image',
      'image_path': '../../etc/passwd',
      'char_start': 10,
    },
    {'id': 'b4', 'kind': 'image', 'char_start': 10},
    {
      'id': 'b5',
      'kind': 'image',
      'image_path': 'images/tail.png',
      'char_start': 90,
      'width': 10,
      'height': 10,
    },
  ],
};

const _chunks = [
  TextChunk(id: 'c1', index: 0, text: 'First.', charStart: 0, charEnd: 6),
  TextChunk(id: 'c2', index: 1, text: 'Second.', charStart: 12, charEnd: 19),
  TextChunk(id: 'c3', index: 2, text: 'Third.', charStart: 20, charEnd: 26),
];

void main() {
  group('parsing', () {
    test('image blocks become BookImages; unsafe or incomplete ones drop', () {
      final b = BookText.fromTextJson(_textJson());
      expect(b.images.map((i) => i.name), ['871648790cc3f8b7.jpg', 'tail.png']);
      final i = b.images.first;
      expect(i.charStart, 10);
      expect((i.width, i.height), (1600, 800));
      expect(i.alt, 'image');
      // Images are display only: no sentences or chapters came from them.
      expect(b.sentences.keys, ['b1:s0']);
    });

    test('survives the slim on-disk copy; an old copy lacks image info', () {
      final b = BookText.fromTextJson(_textJson());
      final back = BookText.fromJson(
        jsonDecode(jsonEncode(b.toJson())) as Map<String, dynamic>,
      );
      expect(back.hasImageInfo, isTrue);
      expect(back.images.map((i) => i.name), [
        '871648790cc3f8b7.jpg',
        'tail.png',
      ]);
      final old = BookText.fromJson({
        'chapters': [
          {'id': 'c', 'title': 't'},
        ],
        'sentences': <String, dynamic>{},
      });
      expect(old.hasImageInfo, isFalse);
      expect(old.images, isEmpty);
    });

    test('the real Sapiens text.json has its 17 pictures', () {
      final f = File(
        '${Platform.environment['HOME']}/aldea/.scratch/kotoba-diag/text.json',
      );
      if (!f.existsSync()) return;
      final b = BookText.fromTextJson(
        jsonDecode(f.readAsStringSync()) as Map<String, dynamic>,
      );
      expect(b.images, hasLength(17));
    });
  });

  group('placement', () {
    final book = BookText.fromTextJson(_textJson());

    test('a picture sits above the first chunk starting at or after it', () {
      final idx = ReadAlongIndex(_chunks, book: book);
      expect(idx.entries[0].imagesBefore, isEmpty);
      expect(idx.entries[1].imagesBefore.map((i) => i.name), [
        '871648790cc3f8b7.jpg',
      ]);
      expect(idx.entries[2].imagesBefore, isEmpty);
      expect(idx.trailingImages.map((i) => i.name), ['tail.png']);
    });

    test('pictures never become entries or change the audio mapping', () {
      final plain = ReadAlongIndex(_chunks);
      final withImages = ReadAlongIndex(_chunks, book: book);
      expect(
        withImages.entries.map((e) => e.id),
        plain.entries.map((e) => e.id),
      );
      final map = TimelineMap(
        const Timeline(
          exportId: 'e1',
          docId: 'd1',
          durationMs: 2000,
          chapters: [],
          segments: [
            TimelineSegment('c1', 's1', 0, 1000),
            TimelineSegment('c2', 's2', 1000, 2000),
          ],
        ),
      );
      expect(
        withImages.locate(map, 1500)!.entry,
        plain.locate(map, 1500)!.entry,
      );
      expect(withImages.seekMs(map, 1, 0), plain.seekMs(map, 1, 0));
    });

    test('a skipped chunk is passed over; no position means no picture', () {
      final b = BookText(
        images: const [
          BookImage(name: 'a.jpg', charStart: 3),
          BookImage(name: 'b.jpg', charStart: -1),
        ],
      );
      final idx = ReadAlongIndex(const [
        TextChunk(id: 'c1', index: 0, text: 'x', charStart: 0, charEnd: 1),
        TextChunk(
          id: 'c2',
          index: 1,
          text: 'skip',
          charStart: 2,
          charEnd: 6,
          skipped: true,
        ),
        TextChunk(id: 'c3', index: 2, text: 'y', charStart: 8, charEnd: 9),
      ], book: b);
      expect(idx.entries, hasLength(2));
      expect(idx.entries[1].imagesBefore.single.name, 'a.jpg');
      expect(idx.trailingImages, isEmpty);
    });
  });

  group('storage', () {
    late Directory dir;
    setUp(() => dir = Directory.systemTemp.createTempSync('imgs'));
    tearDown(() => dir.deleteSync(recursive: true));

    test('ChunkStore saves under <doc>/images, refuses odd names', () async {
      final s = ChunkStore(dir);
      expect(s.hasImage('d1', 'a.jpg'), isFalse);
      await s.saveImage('d1', 'a.jpg', Uint8List.fromList([1, 2, 3]));
      expect(s.hasImage('d1', 'a.jpg'), isTrue);
      expect(
        s.imageFile('d1', 'a.jpg').path,
        endsWith('chunks/d1/images/a.jpg'),
      );
      expect(await s.readImage('d1', 'a.jpg'), [1, 2, 3]);
      expect(await s.readImage('d1', 'b.jpg'), isNull);
      expect(await s.readImage('d1', '../x.jpg'), isNull);
      expect(await s.sizeBytes('d1'), 3);
      await s.deleteBook('d1');
      expect(s.hasImage('d1', 'a.jpg'), isFalse);
    });

    test('an old saved text.json still serves offline', () async {
      final path = '${dir.path}/text.json';
      File(path).writeAsStringSync(
        jsonEncode({
          'chapters': [
            {'id': 'c', 'title': 't'},
          ],
          'sentences': <String, dynamic>{},
        }),
      );
      final offline = BookTextLoader(
        api: () => null,
        docId: 'd1',
        cachePath: path,
      );
      expect((await offline.load())!.chapters, hasLength(1)); // still usable
    });
  });

  group('download', () {
    test(
      'saveBookImages saves the missing ones, skips 404s, retries',
      () async {
        final dir = Directory.systemTemp.createTempSync('imgs');
        addTearDown(() => dir.deleteSync(recursive: true));
        final s = ChunkStore(dir);
        final api = _ImgApi({
          'a.jpg': [1],
          'b.jpg': [2],
        });
        const imgs = [
          BookImage(name: 'a.jpg', charStart: 0),
          BookImage(name: 'b.jpg', charStart: 1),
          BookImage(name: 'gone.jpg', charStart: 2),
        ];
        api.failing.add('b.jpg');
        await expectLater(
          saveBookImages(api, s, 'd1', imgs),
          throwsA(anything),
        );
        expect(s.hasImage('d1', 'a.jpg'), isTrue);
        expect(s.hasImage('d1', 'b.jpg'), isFalse);
        api.failing.clear();
        api.asked.clear();
        await saveBookImages(api, s, 'd1', imgs);
        expect(api.asked, ['b.jpg', 'gone.jpg']); // a.jpg was already saved
        expect(await s.readImage('d1', 'b.jpg'), [2]);
        expect(s.hasImage('d1', 'gone.jpg'), isFalse);
      },
    );
  });

  group('read-along view', () {
    Future<void> open(
      WidgetTester tester,
      BookImageLoader loader, {
      BookText? book,
    }) async {
      SharedPreferences.setMockInitialValues({});
      final store = PlayerStore(await SharedPreferences.getInstance());
      final text = _Text(_chunks, book ?? BookText.fromTextJson(_textJson()));
      final c = PlayerController(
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
        backend: FakeBackend()..duration = const Duration(seconds: 3),
        store: store,
        timeline: const Timeline(
          exportId: 'e1',
          docId: 'd1',
          durationMs: 3000,
          chapters: [],
          segments: [
            TimelineSegment('c1', 's1', 0, 1000),
            TimelineSegment('c2', 's2', 1000, 2000),
            TimelineSegment('c3', 's3', 2000, 3000),
          ],
        ),
        textSource: text,
      );
      addTearDown(c.close);
      await c.init();
      tester.view.physicalSize = const Size(1080, 2400);
      tester.view.devicePixelRatio = 2.8125;
      addTearDown(tester.view.reset);
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: ReadAlongView(controller: c, imageLoader: loader),
          ),
        ),
      );
      await tester.pump();
      await tester.pump();
    }

    testWidgets('renders pictures in order, between the texts', (tester) async {
      final asked = <String>[];
      await open(tester, (doc, name) async {
        asked.add('$doc/$name');
        return Uint8List.fromList(_png);
      });
      await tester.pump();
      expect(asked, contains('d1/871648790cc3f8b7.jpg'));
      final imgs = find.byKey(const Key('book-image'));
      expect(imgs, findsNWidgets(2));
      final first = tester.getTopLeft(find.text('First.')).dy;
      final second = tester.getTopLeft(find.text('Second.')).dy;
      final pic = tester.getTopLeft(imgs.first).dy;
      expect(pic, greaterThan(first));
      expect(pic, lessThan(second));
      // 2:1 picture.
      final size = tester.getSize(imgs.first);
      expect(size.width / size.height, closeTo(2, 0.01));
    });

    testWidgets('tapping a picture opens it zoomable', (tester) async {
      await open(tester, (_, _) async => Uint8List.fromList(_png));
      await tester.pump();
      await tester.tap(find.byKey(const Key('book-image')).first);
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('book-image-zoom')), findsOneWidget);
    });

    testWidgets('unavailable pictures show a small marker, text still reads', (
      tester,
    ) async {
      await open(tester, (_, _) async => null);
      await tester.pump();
      expect(find.byKey(const Key('book-image-missing')), findsNWidgets(2));
      expect(find.text('Second.'), findsOneWidget);
    });

    testWidgets('a throwing loader is treated as unavailable', (tester) async {
      await open(tester, (_, _) async => throw const SocketException('x'));
      await tester.pump();
      expect(find.byKey(const Key('book-image-missing')), findsNWidgets(2));
    });
  });
}

class _ImgApi implements DownloadApi {
  _ImgApi(this.files);

  @override
  Future<bool> chunkBundle(
    String d,
    List<String> ids,
    String e,
    String v,
    void Function(BundlePart part) onPart, {
    bool Function()? cancelled,
  }) async => false;
  final Map<String, List<int>> files;
  final failing = <String>{};
  final asked = <String>[];
  @override
  Future<Uint8List?> docImage(String docId, String name) async {
    asked.add(name);
    if (failing.contains(name)) throw const SocketException('down');
    final b = files[name];
    return b == null ? null : Uint8List.fromList(b);
  }

  @override
  dynamic noSuchMethod(Invocation i) => super.noSuchMethod(i);
}

class _Text implements TextSource {
  _Text(this.chunks, this.book);
  final List<TextChunk> chunks;
  final BookText book;
  @override
  Future<List<TextChunk>> loadChunks() async => chunks;
  @override
  Future<List<ChunkWord>?> loadWords(String chunkId) async => null;
  @override
  Future<BookText?> loadBookText() async => book;
}
