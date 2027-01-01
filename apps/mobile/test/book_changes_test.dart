import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/protocol/book_text.dart';
import 'package:kotoba_companion/protocol/kotoba_api.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/protocol/stream_source.dart';
import 'package:kotoba_companion/protocol/text_models.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/state/chunk_downloader.dart';
import 'package:kotoba_companion/state/download_manager.dart';
import 'package:kotoba_companion/storage/chunk_store.dart';
import 'package:kotoba_companion/storage/download.dart';
import 'package:kotoba_companion/storage/stores.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'chunk_download_test.dart' show FakeDesktop, ch, cid, until, voiceByte;

/// A desktop whose text says which reading of the book it is from, with a
/// picture of its own for each.
class TextDesktop extends FakeDesktop {
  TextDesktop(super.chunks, {super.ready});
  Completer<void>? holdImage;
  int imageCalls = 0;
  Completer<void>? holdDoc;
  bool docFails = false;
  final stops = <String>[];

  @override
  Future<DocSummary> getDoc(String docId) async {
    await holdDoc?.future;
    if (docFails) throw ApiException(502, 'away');
    return super.getDoc(docId);
  }

  @override
  Future<List<TextChunk>> getTextChunks(String docId) async => [
    for (final c in chunks)
      TextChunk(id: c.id, index: c.index, text: 'text ${c.textHash}'),
  ];

  @override
  Future<BookText> getBookText(String docId) async {
    if (textFails) {
      textTries++;
      throw ApiException(502, 'away');
    }
    return BookText.fromJson({
      'chapters': [
        {'id': 'c0', 'title': 'One'},
      ],
      'images': [
        {'name': 'v$textVersion.png'},
      ],
    });
  }

  bool textFails = false;
  int textTries = 0;

  @override
  Future<Uint8List?> docImage(String docId, String name) async {
    imageCalls++;
    await holdImage?.future;
    return Uint8List.fromList([1, 2, 3]);
  }
}

/// A store whose chunk list takes [held] to read.
class SlowStore extends ChunkStore {
  SlowStore(super.root);
  final held = Completer<void>();
  @override
  Future<BookManifest?> manifest(String docId) async {
    await held.future;
    return super.manifest(docId);
  }
}

/// A phone that is full for one chunk list; keeps the voice book.json says
/// at each part that is saved.
class ListlessStore extends ChunkStore {
  ListlessStore(super.root);
  bool full = false;
  final voices = <String?>[];

  @override
  Future<void> writeManifest(BookManifest m, {String? folder}) async {
    if (full) {
      full = false;
      throw const FileSystemException(
        'writeFrom failed',
        '/data/book.json.tmp',
        OSError('No space left on device', 28),
      );
    }
    return super.writeManifest(m, folder: folder);
  }

  @override
  Future<int> saveChunk(
    String docId,
    String chunkId, {
    required Uint8List opus,
    required double? durationS,
    List<ChunkWord>? words,
  }) async {
    voices.add((await manifest(docId))?.voiceId);
    return super.saveChunk(
      docId,
      chunkId,
      opus: opus,
      durationS: durationS,
      words: words,
    );
  }
}

/// Keeps which text each chunk list that was written is of.
class OrderStore extends ChunkStore {
  OrderStore(super.root, Future<void> Function() flush) : super(flush: flush);
  final written = <String?>[];

  @override
  Future<void> writeManifest(BookManifest m, {String? folder}) async {
    await super.writeManifest(m, folder: folder);
    written.add(m.chunks[1].textHash);
  }
}

class _Api implements KotobaApi {
  _Api(this.d);
  final TextDesktop d;
  Completer<void>? holdStop;
  @override
  Future<void> stopSynthesizeAll(String docId) async {
    await holdStop?.future;
    d
      ..stops.add(docId)
      ..queued = false;
  }

  @override
  void close({bool force = false}) {}

  @override
  dynamic noSuchMethod(Invocation i) => throw const SocketException('no');
}

class _App extends AppState {
  _App(SharedPreferences prefs, this._api)
    : super(
        desktopStore: DesktopStore(prefs),
        credentialStore: MemoryCredentialStore(),
      );
  final _Api _api;
  @override
  KotobaApi? get api => _api;
  @override
  bool get isConnected => true;
}

void main() {
  late Directory tmp;
  late ChunkStore store;
  setUp(() {
    tmp = Directory.systemTemp.createTempSync('kotoba_changes');
    store = ChunkStore(tmp);
  });
  tearDown(() async {
    for (var attempt = 0; ; attempt++) {
      try {
        tmp.deleteSync(recursive: true);
        return;
      } on FileSystemException {
        if (attempt >= 40) rethrow;
        await Future<void>.delayed(const Duration(milliseconds: 25));
      }
    }
  });

  const all = {0, 1, 2, 3};
  TextDesktop desktop([Set<int> ready = all]) => TextDesktop(
    [for (var i = 0; i < 4; i++) ch(i, hash: 'old$i')],
    ready: {...ready},
  )..textVersion = 1;

  void readAgain(TextDesktop d, {int part = 1}) {
    d.chunks[part] = ch(part, hash: 'new$part');
    d.textVersion = d.textVersion! + 1;
  }

  BookDownloader downloader(FakeDesktop d, {ChunkStore? on, int batch = 200}) {
    final b = BookDownloader(
      docId: 'doc1',
      title: 'Book',
      store: on ?? store,
      batch: batch,
      api: () => d.down ? null : d,
      poll: const Duration(milliseconds: 20),
      pollMax: const Duration(milliseconds: 80),
      retry: const Duration(milliseconds: 20),
      storageRetry: const Duration(milliseconds: 20),
    );
    addTearDown(b.stop);
    return b;
  }

  String savedText() => File(store.textChunksPath('doc1')).readAsStringSync();

  Future<(DownloadManager, _Api)> manager(
    TextDesktop d, [
    Map<String, Object> prefs = const {},
    DateTime Function()? now,
  ]) async {
    SharedPreferences.setMockInitialValues(prefs);
    final p = await SharedPreferences.getInstance();
    final api = _Api(d);
    final app = _App(p, api);
    final dm = DownloadManager(
      prefs: p,
      baseDir: tmp,
      app: app,
      downloadApi: (_) => d,
      now: now,
    );
    addTearDown(() async {
      for (final b in dm.books.values) {
        await b.stop();
      }
      dm.dispose();
      app.dispose();
    });
    return (dm, api);
  }

  test('new voice, then another text: the one that plays keeps its '
      'own', () async {
    final d = desktop();
    final b = downloader(d)..start();
    await until(() => b.isComplete);
    d
      ..voice = 'bf'
      ..ready.remove(3);
    await b.voiceOnComputer('kokoro', 'bf');
    await until(() => b.replacing && b.progress.saved == 3);
    readAgain(d);
    await until(() => b.textVersion == 2);
    expect(savedText(), contains('old1'));
    d.ready.add(3);
    await until(() => b.isComplete);
    expect(savedText(), contains('new1'));
  });

  test('the old voice again, but another text: the saved book stays '
      'whole', () async {
    final d = desktop();
    final b = downloader(d)..start();
    await until(() => b.isComplete);
    d
      ..voice = 'bf'
      ..ready.remove(3);
    await b.voiceOnComputer('kokoro', 'bf');
    await until(() => b.replacing && b.progress.saved == 3);
    d
      ..voice = 'af'
      ..ready.remove(1);
    readAgain(d);
    await until(() => b.textVersion == 2);
    expect(await store.savedIds('doc1'), hasLength(4));
    expect(savedText(), contains('old1'));
    d.ready.addAll(all);
    await until(() => b.isComplete);
    expect(savedText(), contains('new1'));
    expect((await store.manifest('doc1'))!.chunks[1].textHash, 'new1');
  });

  test('a whole book that only got longer: just the rest is fetched', () async {
    final d = desktop();
    final b = downloader(d)..start();
    await until(() => b.isComplete);
    d.fetched.clear();
    d.chunks.add(ch(4, hash: 'old4'));
    d
      ..ready.add(4)
      ..textVersion = 2;
    expect(await b.textOnComputer(await d.getDoc('doc1')), isTrue);
    await until(() => b.isComplete);
    expect(d.fetched, [cid(4)]);
    expect(b.progress.saved, 5);
    expect(savedText(), contains('old4'));
  });

  test('parts left out since do not make a book look complete', () async {
    final d = desktop({0, 1});
    var b = downloader(d)..start();
    await until(() => b.progress.saved == 2);
    d
      ..chunks[0] = ch(0, skipped: true, hash: 'old0')
      ..chunks[1] = ch(1, skipped: true, hash: 'old1')
      ..skips = 'skip_references';
    await until(() => b.progress.total == 2);
    await until(() => b.status == BookDownloadStatus.waiting);
    d.ready.add(2);
    await until(() => b.progress.saved == 1);
    await until(() => b.status == BookDownloadStatus.waiting);
    await b.stop();
    d.down = true;
    b = downloader(d);
    await b.restorePaused();
    expect(b.isComplete, isFalse);
    expect(b.progress.saved, 1);
    expect(b.progress.total, 2);
  });

  test('another text while the old pictures come in: gets its own', () async {
    final d = desktop()
      ..holdImage = Completer()
      ..holdAudio = Completer();
    final b = downloader(d, batch: 1)..start();
    await until(() => d.imageCalls == 1);
    readAgain(d);
    d.holdAudio!.complete();
    await until(() => b.textVersion == 2);
    d.holdImage!.complete();
    await until(() => b.isComplete);
    expect(store.hasImage('doc1', 'v2.png'), isTrue);
  });

  test('the text is not saved without knowing which one it is', () async {
    final d = desktop({0, 1})..holdImage = Completer();
    final b = downloader(d, batch: 1)..start();
    await until(() => b.textVersion == 1);
    d.holdAudio = Completer();
    readAgain(d);
    d.ready.addAll(all);
    // The new chunk list came; the text itself did not, and after that the
    // computer can't say which text it has.
    d.textFails = true;
    d.holdImage!.complete();
    await until(() => d.textTries > 0);
    d
      ..docFails = true
      ..textFails = false;
    d.holdAudio!.complete();
    await Future<void>.delayed(const Duration(milliseconds: 200));
    d.docFails = false;
    await until(() => b.isComplete);
    expect(b.textVersion, 2);
  });

  test('the chunk list came, and before the text did it changed', () async {
    final d = desktop()..textFails = true;
    final b = downloader(d, batch: 1)..start();
    await until(() => d.textTries > 0 && b.progress.saved > 0);
    readAgain(d);
    d.textFails = false;
    await until(() => b.isComplete);
    // Complete just before it looked again: the next listing tells it.
    await b.textOnComputer(await d.getDoc('doc1'));
    await until(() => b.isComplete);
    expect(b.textVersion, 2);
    expect((await store.manifest('doc1'))!.chunks[1].textHash, 'new1');
    expect(savedText(), contains('new1'));
  });

  for (final had in [
    <int>{},
    {0, 1},
  ]) {
    test('phone full as the voice changes, with ${had.length} parts: none '
        'is saved under the old voice', () async {
      final full = ListlessStore(tmp);
      final d = desktop(had);
      final b = downloader(d, on: full)..start();
      await until(
        () =>
            b.status == BookDownloadStatus.waiting &&
            b.progress.saved == had.length &&
            b.textVersion == 1,
      );
      full
        ..voices.clear()
        ..full = true;
      d
        ..voice = 'bf'
        ..ready.addAll(all);
      await until(() => b.isComplete && b.doc!.voiceId == 'bf');
      expect(full.voices, List.filled(4, 'bf'));
    });
  }

  test(
    'a late write of the old chunk list does not undo the new one',
    () async {
      Completer<void>? disk;
      final slow = OrderStore(tmp, () async => disk?.future);
      final d = desktop({0, 1});
      final b = downloader(d, on: slow)..start();
      await until(
        () => b.status == BookDownloadStatus.waiting && b.textVersion == 1,
      );
      final busy = disk = Completer<void>();
      final audio = d.holdAudio = Completer<void>();
      d.ready.add(2);
      await until(() => b.status == BookDownloadStatus.transferring);
      final asked = d.holdDoc = Completer<void>();
      audio.complete();
      await until(() => b.progress.saved == 3);
      await Future<void>.delayed(const Duration(milliseconds: 50));
      // It is asking about the book again now.
      b
        ..pause() // writes the list, behind a slow disk
        ..resume();
      readAgain(d);
      asked.complete();
      await Future<void>.delayed(const Duration(milliseconds: 200));
      disk = null;
      busy.complete();
      await until(() => b.textVersion == 2 && slow.written.contains('new1'));
      await Future<void>.delayed(const Duration(milliseconds: 100));
      // Once the new list is there, the old one is not written again.
      final first = slow.written.indexOf('new1');
      expect(first, isNonNegative);
      expect(slow.written.skip(first), everyElement('new1'));
    },
  );

  test(
    'audio of a newer text than the chunk list is not taken for it',
    () async {
      final d = TextDesktop(
        [for (var i = 0; i < 4; i++) ch(i, hash: 'a$i')],
        ready: {0, 1},
      )..bundles = true;
      final b = BookDownloader(
        docId: 'doc1',
        title: 'Book',
        store: store,
        api: () => d,
        poll: const Duration(milliseconds: 20),
        pollMax: const Duration(milliseconds: 20),
        retry: const Duration(milliseconds: 20),
      )..start();
      await until(() => b.progress.saved == 2);
      // Read again on the computer, which can't say so just now.
      d.docFails = true;
      d.chunks.setAll(0, [
        ch(0, hash: 'a0'),
        for (var i = 1; i < 4; i++) ch(i, hash: 'n$i'),
      ]);
      d.ready.addAll({0, 1, 2, 3});
      await Future<void>.delayed(const Duration(milliseconds: 200));
      expect(await store.savedIds('doc1'), {cid(0), cid(1)});
      expect(b.error, isNull); // it has a voice: nothing for the user to do
      d.docFails = false;
      await until(() => b.isComplete);
      expect((await b.readManifest())!.chunks[3].textHash, 'n3');
      b.dispose();
    },
  );

  test('parts without their chunk list may be anything: not kept', () async {
    final d = desktop({0, 1});
    var b = downloader(d)..start();
    await until(() => b.progress.saved == 2);
    await b.stop();
    // The phone was full when it was written, then the app was closed.
    File('${store.bookDir('doc1').path}/book.json').deleteSync();
    d
      ..voice = 'bf'
      ..ready.addAll(all);
    store = ChunkStore(tmp);
    b = downloader(d)..start();
    await until(() => b.isComplete);
    for (var i = 0; i < 4; i++) {
      expect((await store.readOpus('doc1', cid(i)))!.first, voiceByte('bf', i));
    }
  });

  test('resumed while its files are still being read', () async {
    final d = desktop({0, 1});
    final first = downloader(d)..start();
    await until(() => first.progress.saved == 2);
    await first.stop();
    readAgain(d);
    d
      ..fetched.clear()
      ..ready.addAll(all);
    final slow = SlowStore(tmp);
    final b = downloader(d, on: slow);
    b.textVersion = 1;
    unawaited(b.restorePaused());
    b.resume();
    await Future<void>.delayed(const Duration(milliseconds: 60));
    slow.held.complete();
    await until(() => b.isComplete);
    expect(d.fetched.toSet(), {cid(1), cid(2), cid(3)});
  });

  test('gone from the computer just as the user paused it: stays '
      'paused', () async {
    final d = desktop({0, 1});
    final b = downloader(d)..start();
    await until(() => b.progress.saved == 2);
    d
      ..gone = true
      ..holdDoc = Completer();
    b.connectionChanged(); // it looks
    await Future<void>.delayed(const Duration(milliseconds: 40));
    b.pause();
    d.holdDoc!.complete();
    await Future<void>.delayed(const Duration(milliseconds: 100));
    expect(b.goneFromComputer, isFalse);
    expect(b.status, BookDownloadStatus.paused);
  });

  test('a translation of the old text does not move to the new one', () async {
    BookManifest m(String h) => BookManifest(
      docId: 'doc1',
      title: 'Book',
      engineId: 'kokoro',
      voiceId: 'af',
      chunks: [ch(0, hash: h)],
    );
    final next = ChunkStore.replacementId('doc1');
    await store.writeManifest(m('old'));
    await store.writeManifest(m('new'), folder: next);
    await ChunkStore.writeText(store.textChunksPath('doc1'), 'old');
    await ChunkStore.writeText(
      '${store.textChunksPath('doc1')}.learning.json',
      'old',
    );
    await ChunkStore.writeText(store.textChunksPath(next), 'new');
    expect(store.promote('doc1'), isTrue);
    expect(savedText(), 'new');
    expect(
      File('${store.textChunksPath('doc1')}.learning.json').existsSync(),
      isFalse,
    );
  });

  group('LocalFirstChunkSource, another text on the computer', () {
    Future<LocalFirstChunkSource> saved(Set<int> parts) async {
      final d = desktop(parts);
      final b = downloader(d)..start();
      await until(() => b.progress.saved == parts.length);
      await b.stop();
      readAgain(d);
      d.ready.addAll(all);
      return LocalFirstChunkSource(
        store: store,
        docId: 'doc1',
        remote: _Remote(d),
      );
    }

    test('a whole saved book plays as it was saved', () async {
      final src = await saved(all);
      final open = await src.open();
      expect(open.chunks[1].textHash, 'old1');
      expect((await src.chunkAudio(cid(1)))!.first, voiceByte('af', 1));
    });

    test('a whole one that only got longer: the rest is streamed', () async {
      final d = desktop();
      final b = downloader(d)..start();
      await until(() => b.isComplete);
      await b.stop();
      d.chunks.add(ch(4, hash: 'old4'));
      d.ready.add(4);
      final src = LocalFirstChunkSource(
        store: store,
        docId: 'doc1',
        remote: _Remote(d),
      );
      expect((await src.open()).chunks, hasLength(5));
      expect((await src.chunkAudio(cid(0)))!.length, 1000); // the saved one
      expect(await src.chunkAudio(cid(4)), [99]);
    });

    test('of a partly saved one only what is still right', () async {
      final src = await saved({0, 1});
      final open = await src.open();
      expect(open.chunks[1].textHash, 'new1');
      expect((await src.chunkAudio(cid(0)))!.length, 1000);
      expect(await src.chunkAudio(cid(1)), [99]);
      expect(await src.words(cid(1)), isNull);
      expect(await src.nextSaved(1), isNull);
    });
  });

  group('DownloadManager', () {
    test('another text while paused: its parts are not mixed', () async {
      final d = desktop({0, 1});
      final (dm, _) = await manager(d);
      await dm.startBook(await d.getDoc('doc1'));
      final b = dm.books['doc1']!;
      await until(() => b.progress.saved == 2 && b.textVersion == 1);
      await dm.pauseBook('doc1');
      await until(() => b.status == BookDownloadStatus.paused);
      readAgain(d);
      d
        ..fetched.clear()
        ..ready.addAll(all);
      await dm.noteLibrary([await d.getDoc('doc1')]);
      expect(b.status, BookDownloadStatus.paused);
      await dm.resumeBook('doc1');
      await until(() => b.isComplete);
      expect(d.fetched.toSet(), {cid(1), cid(2), cid(3)});
      expect(savedText(), contains('new1'));
    });

    test('closed while a book is being deleted: it stays deleted', () async {
      final d = desktop();
      final first = downloader(d)..start();
      await until(() => first.isComplete);
      await first.stop();
      final (dm, _) = await manager(d, {
        'chunk_books': jsonEncode([
          {'doc_id': 'doc1', 'title': 'Book'},
        ]),
      });
      await until(() => dm.books['doc1']!.isComplete);
      final gone = dm.deleteBook('doc1');
      // What the next start would find now, with (most of) the files there.
      final p = await SharedPreferences.getInstance();
      final now = {for (final k in p.getKeys()) k: p.get(k)!};
      expect(store.hasBook('doc1'), isTrue);
      await gone;

      final again = downloader(d)..start();
      await until(() => again.isComplete);
      await again.stop();
      final (after, _) = await manager(d, now);
      expect(after.books, isEmpty);
      await until(() => !store.bookDir('doc1').existsSync());
    });

    test('deleted and downloaded again at once: still asked for', () async {
      final d = desktop({0});
      final (dm, api) = await manager(d);
      final doc = await d.getDoc('doc1');
      await dm.startBook(doc);
      await until(() => dm.books['doc1']!.progress.saved == 1);
      api.holdStop = Completer();
      await dm.deleteBook('doc1');
      await dm.startBook(doc);
      await until(() => dm.books['doc1']!.progress.saved == 1);
      api.holdStop!.complete(); // reaches the computer only now
      await until(() => d.stops.isNotEmpty && d.queued);
    });

    test('the clock set back does not freeze the progress', () async {
      final d = desktop({0});
      var back = Duration.zero;
      final (dm, _) = await manager(
        d,
        const {},
        () => DateTime.now().subtract(back),
      );
      await dm.startBook(await d.getDoc('doc1'));
      await until(() => dm.books['doc1']!.progress.saved == 1);
      await Future<void>.delayed(const Duration(milliseconds: 600));
      back = const Duration(hours: 1);
      var told = 0;
      dm.addListener(() => told++);
      d.ready.addAll(all);
      await until(() => dm.books['doc1']!.isComplete);
      await until(() => told > 0, ms: 1500);
    });

    test('sent to the phone while it is being removed: it is there', () async {
      final d = desktop();
      final (dm, _) = await manager(d);
      final doc = await d.getDoc('doc1');
      await dm.startBook(doc);
      await until(() => dm.books['doc1']!.isComplete);
      final gone = dm.removeFromPhone('doc1');
      await dm.sendToPhone(
        DocSummary.fromJson(
          {...doc.toJson()}
            ..remove('voice_id')
            ..remove('settings'),
        ),
      );
      await gone;
      expect(dm.library.contains('doc1'), isTrue);
    });

    test('the pictures of an audiobook file stay', () async {
      final d = desktop();
      final (dm, _) = await manager(d);
      await dm.startBook(await d.getDoc('doc1'));
      await until(() => dm.books['doc1']!.isComplete);
      dm.downloads.add(
        Download(
          exportId: 'e1',
          docId: 'doc1',
          docTitle: 'Book',
          format: 'm4b',
          filename: 'b.m4b',
          path: '${tmp.path}/b.m4b',
          sizeBytes: 1,
          downloadedAt: DateTime(2026),
        ),
      );
      expect(store.hasImage('doc1', 'v1.png'), isTrue);
      await dm.deleteBook('doc1');
      expect(store.hasImage('doc1', 'v1.png'), isTrue);
      expect(await store.savedIds('doc1'), isEmpty);
      expect(ChunkStore(tmp).hasBook('doc1'), isFalse);
    });
  });
}

/// The computer as the player reads from it; its own audio is one byte, 99.
class _Remote implements ChunkSource, VoicedSource {
  _Remote(this.d);
  final TextDesktop d;
  @override
  String get voice => 'kokoro/${d.voice}';
  @override
  Future<StreamBook> open() async =>
      StreamBook.playable(d.chunks, await durations());
  @override
  Future<List<double?>> durations() => d.getDurations('', '', '');
  @override
  Future<BookText?> bookText() async => null;
  @override
  Future<Uint8List?> chunkAudio(String id) async => Uint8List.fromList([99]);
  @override
  Future<void> prioritize(List<String> chunkIds) async {}
  @override
  Future<void> release() async {}
}
