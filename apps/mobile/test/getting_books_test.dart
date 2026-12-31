// Getting books onto the phone: the text before the audio, one disk flush
// for many parts, and what happens when something goes wrong on the way.
import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/player/learning_model.dart';
import 'package:kotoba_companion/protocol/book_text.dart';
import 'package:kotoba_companion/protocol/bundle.dart';
import 'package:kotoba_companion/protocol/kotoba_api.dart';
import 'package:kotoba_companion/protocol/learning.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/protocol/text_models.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/state/chunk_downloader.dart';
import 'package:kotoba_companion/state/phone_library.dart';
import 'package:kotoba_companion/state/text_library.dart';
import 'package:kotoba_companion/state/upload_manager.dart';
import 'package:kotoba_companion/storage/chunk_store.dart';
import 'package:kotoba_companion/storage/disk_flush.dart';
import 'package:kotoba_companion/storage/stores.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'chunk_download_test.dart' show FakeDesktop, ch, cid, until;

DocSummary _doc(
  String id, {
  int? version,
  String filename = 'b.epub',
  bool learning = false,
}) => DocSummary(
  id: id,
  title: 'Book $id',
  filename: filename,
  format: 'epub',
  status: 'ready',
  hasCover: false,
  engineId: 'kokoro',
  voiceId: 'af',
  textVersion: version,
  learning: learning,
);

/// Writes down the order things are asked in.
class _Desk extends FakeDesktop {
  _Desk(super.chunks, {super.ready});
  final log = <String>[];
  int textFailures = 0;
  Completer<void>? holdText;

  @override
  Future<List<TextChunk>> getTextChunks(String docId) async {
    log.add('text $docId');
    if (textFailures > 0) {
      textFailures--;
      throw ApiException(500, 'busy');
    }
    await holdText?.future;
    return super.getTextChunks(docId);
  }

  @override
  Future<BookText> getBookText(String docId) async => const BookText(
    chapters: [BookChapter(id: 'c', title: 'One')],
  );

  @override
  Future<Uint8List?> chunkAudio(String d, String id, String e, String v) {
    log.add('audio');
    return super.chunkAudio(d, id, e, v);
  }
}

class _NoTranslation extends _Desk {
  _NoTranslation(super.chunks, {super.ready});
  final never = Completer<ReferenceText?>();
  @override
  Future<ReferenceText?> getReferenceText(String docId) => never.future;
}

/// One Ogg page holding [body] bytes.
Uint8List _page(int body) => Uint8List.fromList([
  ...'OggS'.codeUnits,
  ...List.filled(22, 0),
  1,
  body,
  ...List.filled(body, 7),
]);

class _UploadApi extends KotobaApi {
  final sent = <bool>[]; // reuse, per upload
  List<Object> failures = [];
  int listed = 0;

  @override
  Future<List<DocSummary>> listDocs() async {
    listed++;
    return const [];
  }

  @override
  Future<DocSummary> uploadDocument(
    File file, {
    String? filename,
    String? mime,
    bool reuse = false,
    ProgressCallback? onProgress,
    CancelToken? cancel,
    Duration stall = kStallTimeout,
    Duration responseTimeout = const Duration(seconds: 60),
  }) async {
    sent.add(reuse);
    if (failures.isNotEmpty) throw failures.removeAt(0);
    return _doc('new');
  }
}

void main() {
  late Directory tmp;
  setUp(() => tmp = Directory.systemTemp.createTempSync('kotoba-get'));
  tearDown(() => tmp.deleteSync(recursive: true));

  BookDownloader book(
    ChunkStore store,
    FakeDesktop d, {
    Future<({String chunks, String book})?> Function(DocSummary)? savedText,
  }) => BookDownloader(
    docId: 'doc1',
    title: 'Book',
    store: store,
    api: () => d,
    savedText: savedText,
    poll: const Duration(milliseconds: 20),
    pollMax: const Duration(milliseconds: 80),
    retry: const Duration(milliseconds: 20),
    batch: 50,
  );

  group('saving parts', () {
    test('one flush for all of them, before size.json counts them', () async {
      var flushes = 0;
      final counted = <bool>[]; // was size.json there at each flush?
      late final ChunkStore store;
      store = ChunkStore(
        tmp,
        flush: () async {
          flushes++;
          counted.add(
            File('${store.bookDir('doc1').path}/size.json').existsSync(),
          );
        },
      );
      final d = FakeDesktop(
        [for (var i = 0; i < 40; i++) ch(i)],
        ready: {for (var i = 0; i < 40; i++) i},
      )..bundles = true;
      final b = book(store, d)..start();
      await until(() => b.isComplete);
      await b.stop();
      expect(flushes, inInclusiveRange(1, 3));
      expect(counted.first, isFalse);
      expect(
        File('${store.bookDir('doc1').path}/size.json').existsSync(),
        true,
      );
      b.dispose();
    });

    test('parts a dead battery left damaged are fetched again', () async {
      final store = ChunkStore(tmp);
      final d = FakeDesktop(
        [for (var i = 0; i < 4; i++) ch(i)],
        ready: {0, 1, 2},
      );
      final first = book(store, d)..start();
      await until(() => first.progress.saved == 3);
      await first.stop();
      first.dispose();
      store.opusFile('doc1', cid(0)).writeAsBytesSync([]);
      store.opusFile('doc1', cid(1)).writeAsBytesSync(List.filled(500, 0));
      d.fetched.clear();
      d.ready.add(3);
      final again = book(ChunkStore(tmp), d)..start();
      await until(() => again.isComplete);
      expect(d.fetched.toSet(), {cid(0), cid(1), cid(3)});
      expect(store.opusFile('doc1', cid(0)).lengthSync(), 1000);
      again.dispose();
    });

    test('isWholeOgg', () {
      final two = Uint8List.fromList([..._page(20), ..._page(9)]);
      expect(isWholeOgg(two), isTrue);
      for (final n in [3, 30, 49, two.length - 1]) {
        expect(isWholeOgg(Uint8List.sublistView(two, 0, n)), n == 3);
      }
      expect(isWholeOgg(Uint8List.fromList([...two, 0, 0, 0])), isFalse);
      expect(isWholeOgg(Uint8List(0)), isFalse);
      expect(isWholeOgg(Uint8List(100)), isFalse);
    });

    test('the system flush itself runs', () => flushDisk());
  });

  group('the text first', () {
    test('no audio is asked for before the text is saved', () async {
      final store = ChunkStore(tmp);
      final d = _Desk([ch(0), ch(1)], ready: {0, 1})
        ..holdText = Completer<void>();
      final b = book(store, d)..start();
      await until(() => d.log.isNotEmpty);
      await Future<void>.delayed(const Duration(milliseconds: 60));
      expect(d.log, ['text doc1']);
      d.holdText!.complete();
      await until(() => b.isComplete);
      expect(d.log, ['text doc1', 'audio', 'audio']);
      expect(File(store.bookTextPath('doc1')).existsSync(), isTrue);
      b.dispose();
    });

    test('text that came with the part list is not asked for again (#354)', () async {
      final store = ChunkStore(tmp);
      final d = _Desk([ch(0)], ready: {0})..textWithChunks = true;
      final b = book(store, d)..start();
      await until(() => b.isComplete);
      // The one of the part list itself.
      expect(d.log, ['text doc1', 'audio']);
      expect(File(store.textChunksPath('doc1')).existsSync(), isTrue);
      b.dispose();
    });

    test('text the phone has already is not fetched twice', () async {
      final store = ChunkStore(tmp);
      final d = _Desk([ch(0)], ready: {0});
      final texts = TextLibrary(baseDir: tmp, api: () => d);
      final b = book(
        store,
        d,
        savedText: (_) => texts.current(_doc('doc1', version: 3)),
      )..start();
      await until(() => b.isComplete);
      expect(d.log, ['text doc1', 'audio']);
      expect(
        File(store.textChunksPath('doc1')).readAsStringSync(),
        File(texts.chunksPath('doc1')).readAsStringSync(),
      );
      b.dispose();
    });

    test(
      'a book being learned gets its translation beside it (#325)',
      () async {
        final store = ChunkStore(tmp);
        final d = _Desk([ch(0)], ready: {0})
          ..reference = const ReferenceText(
            language: 'nl',
            machine: false,
            matches: [
              (sentences: ['b0:s0'], text: 'Een.'),
            ],
          );
        final texts = TextLibrary(baseDir: tmp, api: () => d);
        final b = book(
          store,
          d,
          savedText: (_) => texts.current(_doc('doc1', version: 3)),
        )..start();
        await until(() => b.isComplete);
        expect(
          File(learningSidecarPath(store.textChunksPath('doc1'))).existsSync(),
          isTrue,
        );
        b.dispose();
      },
    );

    test('a translation saved half made is completed the next time', () async {
      const half = ReferenceText(
        language: 'nl',
        machine: true,
        matches: [
          (sentences: ['b0:s0'], text: 'Een.'),
        ],
      );
      final d = _Desk([ch(0)])..reference = half;
      String saved(TextLibrary t) =>
          File(learningSidecarPath(t.chunksPath('doc1'))).readAsStringSync();
      final texts = TextLibrary(baseDir: tmp, api: () => d);
      await texts.sync([_doc('doc1', version: 3, learning: true)]);
      expect(saved(texts), isNot(contains('Twee.')));
      // It went on while the phone was away.
      d.reference = ReferenceText(
        language: 'nl',
        machine: true,
        matches: [
          ...half.matches,
          (sentences: ['b0:s1'], text: 'Twee.'),
        ],
      );
      final later = TextLibrary(baseDir: tmp, api: () => d);
      await later.sync([_doc('doc1', version: 3, learning: true)]);
      expect(saved(later), contains('Twee.'));
      // Not for every listing: a novel's is a megabyte or more.
      d.reference = half;
      await later.sync([_doc('doc1', version: 3, learning: true)]);
      expect(saved(later), contains('Twee.'));
      // Out of reach, what there is stays.
      await TextLibrary(
        baseDir: tmp,
        api: () => null,
      ).sync([_doc('doc1', version: 3, learning: true)]);
      expect(saved(later), contains('Twee.'));
    });

    test('a translation that never comes does not hold the audio up', () async {
      final store = ChunkStore(tmp);
      final d = _NoTranslation([ch(0), ch(1)], ready: {0, 1});
      final b = book(store, d)..start();
      await until(() => b.progress.saved == 2);
      expect(File(store.bookTextPath('doc1')).existsSync(), isTrue);
      d.never.complete(null);
      await until(() => b.isComplete);
      b.dispose();
    });

    test('text that fails holds nothing up, and still comes', () async {
      final store = ChunkStore(tmp);
      final d = _Desk([ch(0)], ready: {0})..textFailures = 2;
      final b = book(store, d)..start();
      await until(() => b.progress.saved == 1);
      await until(() => b.isComplete);
      expect(b.hasText, isTrue); // not complete without it
      expect(File(store.bookTextPath('doc1')).existsSync(), isTrue);
      b.dispose();
    });

    test('a complete book without its text gets it later', () async {
      final store = ChunkStore(tmp);
      final d = _Desk([ch(0)], ready: {0})..textFailures = 100;
      final b = book(store, d)..start();
      await until(() => b.isComplete); // the text is given up on
      expect(b.hasText, isFalse);
      d.textFailures = 0;
      await Future<void>.delayed(const Duration(milliseconds: 20));
      await b.fetchMissingText(_doc('doc1'));
      expect(b.hasText, isTrue);
      expect(File(store.bookTextPath('doc1')).existsSync(), isTrue);
      b.dispose();
    });

    test('a book just sent does not wait for the listing under way', () async {
      final d = _Desk([ch(0)])..holdText = Completer<void>();
      final texts = TextLibrary(baseDir: tmp, api: () => d);
      final listing = texts.sync([_doc('a'), _doc('b'), _doc('c')]);
      await until(() => d.log.length == 1);
      final sent = texts.fetch(_doc('mine'));
      await until(() => d.log.contains('text mine'));
      expect(d.log, ['text a', 'text mine']);
      d.holdText!.complete();
      await Future.wait([listing, sent]);
      // All of them are in the index, whichever was written last.
      final later = TextLibrary(baseDir: tmp, api: () => null);
      for (final id in ['a', 'b', 'c', 'mine']) {
        expect(later.has(id), isTrue, reason: id);
      }
    });
  });

  test(
    'parts listed as ready that never come are not asked for nonstop',
    () async {
      final d = _Absent([ch(0), ch(1)], ready: {0, 1})..bundles = true;
      final b = book(ChunkStore(tmp), d)..start();
      await Future<void>.delayed(const Duration(milliseconds: 300));
      expect(d.bundleCalls, inInclusiveRange(1, 10));
      b.dispose();
    },
  );

  test(
    'a bare row of the queue does not wipe what the Library knows',
    () async {
      final l = PhoneLibrary(file: File('${tmp.path}/l.json'));
      await l.add(_doc('a'));
      await l.add(_doc('a', filename: ''));
      expect(l.doc('a')!.filename, 'b.epub');
      await l.add(_doc('new', filename: '')); // all there is to know
      expect(l.contains('new'), isTrue);
    },
  );

  test("last_active_at is told by the phone's own clock", () async {
    // The desktop's clock is an hour ahead: it read on ten minutes ago.
    final desktopNow = DateTime.now().toUtc().add(const Duration(hours: 1));
    final active = desktopNow.subtract(const Duration(minutes: 10));
    final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    addTearDown(() => server.close(force: true));
    server.listen((req) async {
      await req.drain<void>();
      req.response.headers.date = desktopNow;
      req.response.headers.contentType = ContentType.json;
      req.response.write(
        jsonEncode({
          ..._doc('a').toJson(),
          'last_active_at': active.toIso8601String(),
        }),
      );
      await req.response.close();
    });
    final client = HttpClient()
      ..connectionFactory = (_, _, _) =>
          Socket.startConnect(InternetAddress.loopbackIPv4, server.port);
    final api = KotobaApi(client: client);
    addTearDown(api.close);
    final at = DateTime.parse((await api.getDoc('a')).lastActiveAt!);
    final ago = DateTime.now().difference(at);
    expect((ago - const Duration(minutes: 10)).abs().inSeconds, lessThan(5));
  });

  test('a stalled transfer is dropped once the desktop is back', () async {
    final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    addTearDown(() => server.close(force: true));
    server.listen((req) async {
      await req.drain<void>();
      req.response.bufferOutput = false;
      req.response.add([1, 2, 3]); // and then nothing more
      await req.response.flush();
    });
    final client = HttpClient()
      ..connectionFactory = (_, _, _) =>
          Socket.startConnect(InternetAddress.loopbackIPv4, server.port);
    final api = KotobaApi(client: client);
    addTearDown(api.close);
    final got = expectLater(
      api.chunkAudio('d', 'c', 'e', 'v'),
      throwsA(isA<TransferStalled>()),
    );
    await until(() => api.movedWithin(const Duration(seconds: 5)));
    api.dropStalled(const Duration(seconds: 5)); // it moved just now: stays
    await Future<void>.delayed(const Duration(milliseconds: 50));
    api.dropStalled(const Duration(milliseconds: 20));
    await got.timeout(const Duration(seconds: 2));
  });

  test('a part that waits for the graphics card is not only not ready', () async {
    final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    addTearDown(() => server.close(force: true));
    server.listen((req) async {
      await req.drain<void>();
      req.response.statusCode = 404;
      req.response.write('{"status":"pending","waiting_for":"graphics_card"}');
      await req.response.close();
    });
    final client = HttpClient()
      ..connectionFactory = (_, _, _) =>
          Socket.startConnect(InternetAddress.loopbackIPv4, server.port);
    final api = KotobaApi(client: client);
    addTearDown(api.close);
    expect(await api.chunkAudio('d', 'c', 'e', 'v'), isNull);
    expect(api.waitsForCard, {'e'});
  });

  group('sending a book', () {
    Future<(AppState, UploadManager, _UploadApi)> rig({String? version}) async {
      SharedPreferences.setMockInitialValues({});
      final prefs = await SharedPreferences.getInstance();
      final app = AppState(
        desktopStore: DesktopStore(prefs),
        credentialStore: MemoryCredentialStore(),
      );
      if (version != null) {
        await app.desktopStore.saveDesktopVersion(version);
      }
      final api = _UploadApi();
      app
        ..desktop = const DesktopRecord(id: 'd', name: 'PC', fp: 'ab')
        ..credentials = const Credentials('a', 'b')
        ..status = ConnStatus.connected
        ..api = api;
      final um = UploadManager(
        queue: UploadQueue(prefs),
        app: app,
        stagingDir: tmp,
      )..setbackWait = Duration.zero;
      return (app, um, api);
    }

    File epub(String name) =>
        File('${tmp.path}/$name')
          ..writeAsBytesSync([0x50, 0x4B, 3, 4, ...List.filled(100, 1)]);

    test('a file that is gone fails, and the connection stays', () async {
      final (app, um, api) = await rig();
      await um.queue.add('${tmp.path}/nope.epub', 'nope.epub');
      await um.flush();
      expect(um.items.single.status, UploadStatus.failed);
      expect(um.items.single.error, contains('no longer on this phone'));
      expect(app.isConnected, isTrue);
      expect(api.sent, isEmpty);
    });

    test('a long Japanese name: 255 bytes are 85 characters', () async {
      final (app, um, _) = await rig();
      app.status = ConnStatus.searching; // it stays in line
      final name = '${'吾輩は猫である' * 14}.epub';
      expect(await um.enqueue(epub('a.epub').path, name: name), isNull);
      expect(um.items.single.name, name);
      expect(File(um.items.single.path).existsSync(), isTrue);
      expect(um.items.single.path, endsWith('.epub'));
    });

    test('Kotoba just starting on the computer is not a refusal', () async {
      final (_, um, api) = await rig();
      api.failures = [ApiException(502, ''), ApiException(503, '')];
      await um.enqueue(epub('a.epub').path);
      await until(() => um.items.single.status == UploadStatus.done);
      expect(api.sent.length, 3);
    });

    test('but it is not tried forever', () async {
      final (_, um, api) = await rig();
      api.failures = [for (var i = 0; i < 50; i++) ApiException(502, '')];
      await um.enqueue(epub('a.epub').path);
      await until(() => um.items.single.status == UploadStatus.failed);
      expect(api.sent.length, 6);
    });

    test('sent again, the computer compares the file, not its name', () async {
      final (app, um, api) = await rig(version: '9.9.9');
      api.failures = [const SocketException('gone')];
      await um.enqueue(epub('scan.epub').path);
      await until(() => !app.isConnected);
      await until(() => um.items.single.status == UploadStatus.queued);
      app.status = ConnStatus.connected;
      await um.flush();
      expect(um.items.single.status, UploadStatus.done);
      expect(api.sent, [false, true]);
      expect(api.listed, 0);
    });
  });
}

/// Says parts are ready, and has none when asked.
class _Absent extends FakeDesktop {
  _Absent(super.chunks, {super.ready});
  @override
  Future<bool> chunkBundle(
    String docId,
    List<String> chunkIds,
    String e,
    String v,
    void Function(BundlePart part) onPart, {
    bool Function()? cancelled,
  }) async {
    bundleCalls++;
    for (final id in chunkIds) {
      onPart(BundlePart(id, 'pending'));
    }
    return true;
  }
}
