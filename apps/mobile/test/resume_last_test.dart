import 'dart:convert';
import 'dart:io';

import 'package:audio_service/audio_service.dart';
import 'package:flutter/widgets.dart' show AppLifecycleState;
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/player/audio_handler.dart';
import 'package:kotoba_companion/player/player_controller.dart';
import 'package:kotoba_companion/player/player_host.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/state/text_library.dart';
import 'package:kotoba_companion/storage/chunk_store.dart';
import 'package:kotoba_companion/storage/download.dart';
import 'package:kotoba_companion/storage/stores.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'player_test.dart' show FakeBackend;
import 'stream_test.dart' show FakeStreamBackend;

Download _dl(String id) => Download(
  exportId: id,
  docId: 'doc-$id',
  docTitle: 'Book $id',
  format: 'm4b',
  filename: 'a.m4b',
  path: '/nowhere/a.m4b',
  sizeBytes: 1,
  downloadedAt: DateTime.fromMillisecondsSinceEpoch(0),
);

void main() {
  test('play with no controller resumes the last book', () async {
    var calls = 0;
    final h = KotobaAudioHandler()
      ..resumeLast = () async {
        calls++;
        return true;
      };
    await h.play();
    expect(calls, 1);
  });

  test('play with no controller and nothing to resume does nothing', () async {
    final h = KotobaAudioHandler()..resumeLast = () async => false;
    await h.play(); // no throw
    final bare = KotobaAudioHandler(
      resumeWait: const Duration(milliseconds: 20),
    );
    await bare.play(); // callback never set: gives up after the wait
  });

  test('play before the app layer is ready waits for it', () async {
    var calls = 0;
    final h = KotobaAudioHandler();
    final f = h.play();
    h.resumeLast = () async {
      calls++;
      return true;
    };
    await f;
    expect(calls, 1);
  });

  test('play with a controller attached forwards, no resume', () async {
    SharedPreferences.setMockInitialValues({});
    final store = PlayerStore(await SharedPreferences.getInstance());
    final b = FakeBackend();
    final c = PlayerController(
      download: _dl('e1'),
      backend: b,
      store: store,
      syncer: PositionSyncer(store: store, api: () => null),
    );
    addTearDown(c.close);
    await c.init();
    var calls = 0;
    final h = KotobaAudioHandler()
      ..resumeLast = () async {
        calls++;
        return true;
      };
    h.attach(c);
    await h.play();
    expect(b.playing, isTrue);
    expect(calls, 0);
    h.attach(null);
  });

  test('PlayerStore remembers the last played book', () async {
    SharedPreferences.setMockInitialValues({});
    final store = PlayerStore(await SharedPreferences.getInstance());
    expect(store.lastPlayed(), isNull);
    await store.saveLastPlayed('stream', 'd1');
    expect(store.lastPlayed(), (kind: 'stream', id: 'd1'));
  });

  test(
    'PlayerHost.resumeLast: none -> false; download -> opens + plays',
    () async {
      SharedPreferences.setMockInitialValues({});
      final store = PlayerStore(await SharedPreferences.getInstance());
      final b = FakeBackend();
      final host = _host(await SharedPreferences.getInstance(), store, b, {
        'e1': _dl('e1'),
      });
      addTearDown(host.close);
      expect(await host.resumeLast(), isFalse);
      await store.saveLastPlayed('download', 'missing');
      expect(await host.resumeLast(), isFalse);
      await store.saveLastPlayed('download', 'e1');
      expect(await host.resumeLast(), isTrue);
      expect(host.current?.download.exportId, 'e1');
      expect(b.playing, isTrue);
    },
  );
  test('the recent root offers the last book as one playable item', () async {
    final h = KotobaAudioHandler(
      coverArt: (docId) async => Uri.parse('content://x/$docId'),
    );
    expect(await h.getChildren(AudioService.recentRootId), isEmpty); // no cb
    h.lastBook = () async => (id: 'e1', docId: 'doc-e1', title: 'Book e1');
    final items = await h.getChildren(AudioService.recentRootId);
    expect(items.length, 1);
    expect(items.single.id, 'e1');
    expect(items.single.title, 'Book e1');
    expect(items.single.playable, isTrue);
    expect(items.single.artUri, Uri.parse('content://x/doc-e1'));
    expect(await h.getChildren(AudioService.browsableRootId), isEmpty);
    h.lastBook = () async => null;
    expect(await h.getChildren(AudioService.recentRootId), isEmpty);
  });

  test(
    'a saved book resumed offline is still one being learned (#325)',
    () async {
      SharedPreferences.setMockInitialValues({});
      final prefs = await SharedPreferences.getInstance();
      final dir = Directory.systemTemp.createTempSync('kotoba_resume');
      addTearDown(() => dir.deleteSync(recursive: true));
      final chunks = ChunkStore(dir);
      await chunks.writeManifest(
        BookManifest(
          docId: 'd1',
          title: 'Book',
          engineId: 'kokoro',
          voiceId: 'ef_dora',
          chunks: const [],
        ),
      );
      Directory('${dir.path}/texts').createSync();
      File('${dir.path}/texts/index.json').writeAsStringSync(
        jsonEncode([
          {
            'id': 'd1',
            'title': 'Book',
            'status': 'ready',
            'language': 'es',
            'learning': true,
          },
        ]),
      );
      final store = PlayerStore(prefs);
      await store.saveLastPlayed('stream', 'd1');
      final host = PlayerHost(
        app: AppState(
          desktopStore: DesktopStore(prefs),
          credentialStore: MemoryCredentialStore(),
        ),
        store: store,
        chunkStore: chunks,
        texts: TextLibrary(baseDir: dir, api: () => null),
        streamBackendFactory: (_) => FakeStreamBackend(),
      );
      addTearDown(host.close);
      await host.resumeLast();
      expect(host.current!.learning!.language(), 'es');
    },
  );

  test('a book opened paused from the Library keeps the playing one loaded '
      'until it is played', () async {
    SharedPreferences.setMockInitialValues({});
    final prefs = await SharedPreferences.getInstance();
    final store = PlayerStore(prefs);
    final backends = <FakeBackend>[];
    final host = PlayerHost(
      app: AppState(
        desktopStore: DesktopStore(prefs),
        credentialStore: MemoryCredentialStore(),
      ),
      store: store,
      backendFactory: () {
        final f = FakeBackend();
        backends.add(f);
        return f;
      },
    );
    addTearDown(host.close);
    final a = await host.open(_dl('a'));
    await a.play();
    await Future<void>.delayed(Duration.zero);
    expect(store.lastPlayed(), (kind: 'download', id: 'a'));

    // Only looked at: a stays the loaded (and playing) book.
    final b = await host.open(_dl('b'), preview: true);
    expect(host.current, a);
    expect(host.preview, b);
    expect(backends.first.playing, isTrue);
    expect(store.lastPlayed(), (kind: 'download', id: 'a'));

    // Closing its screen without playing lets it go; a is untouched.
    await host.dropPreview(b);
    expect(host.preview, isNull);
    expect(host.current, a);
    expect(backends.first.disposed, isFalse);

    // Played: it takes a's place.
    final c = await host.open(_dl('c'), preview: true);
    await c.play();
    await Future<void>.delayed(Duration.zero);
    expect(host.current, c);
    expect(host.preview, isNull);
    expect(backends.first.disposed, isTrue);
    expect(store.lastPlayed(), (kind: 'download', id: 'c'));
  });

  test('a book paused in the background lets the link go after a while; '
      'play takes it again', () async {
    SharedPreferences.setMockInitialValues({});
    final prefs = await SharedPreferences.getInstance();
    final app = AppState(
      desktopStore: DesktopStore(prefs),
      credentialStore: MemoryCredentialStore(),
    );
    final host = PlayerHost(
      app: app,
      store: PlayerStore(prefs),
      backendFactory: FakeBackend.new,
      listenGrace: const Duration(milliseconds: 30),
    );
    addTearDown(host.close);
    final c = await host.open(_dl('a'));
    await c.play();
    await Future<void>.delayed(Duration.zero);
    expect(app.listenHolds, 1);
    await c.pause();
    await Future<void>.delayed(Duration.zero);
    host.didChangeAppLifecycleState(AppLifecycleState.paused);
    expect(app.listenHolds, 1); // a short pause keeps it
    await Future<void>.delayed(const Duration(milliseconds: 60));
    expect(app.listenHolds, 0);
    await c.play();
    await Future<void>.delayed(Duration.zero);
    expect(app.listenHolds, 1);
  });

  test('PlayerHost.lastBook reads the last played download', () async {
    SharedPreferences.setMockInitialValues({});
    final prefs = await SharedPreferences.getInstance();
    final store = PlayerStore(prefs);
    final host = _host(prefs, store, FakeBackend(), {'e1': _dl('e1')});
    addTearDown(host.close);
    expect(await host.lastBook(), isNull);
    await store.saveLastPlayed('download', 'e1');
    final b = await host.lastBook();
    expect((b!.id, b.docId, b.title), ('e1', 'doc-e1', 'Book e1'));
  });
}

PlayerHost _host(
  SharedPreferences prefs,
  PlayerStore store,
  FakeBackend b,
  Map<String, Download> dls,
) => PlayerHost(
  app: AppState(
    desktopStore: DesktopStore(prefs),
    credentialStore: MemoryCredentialStore(),
  ),
  store: store,
  backendFactory: () => b,
  findDownload: (id) => dls[id],
);
