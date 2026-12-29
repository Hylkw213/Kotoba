import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/logic/download_text.dart';
import 'package:kotoba_companion/player/logic/stream_plan.dart';
import 'package:kotoba_companion/protocol/book_text.dart';
import 'package:kotoba_companion/protocol/bundle.dart';
import 'package:kotoba_companion/protocol/download_api.dart';
import 'package:kotoba_companion/protocol/learning.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/protocol/stream_source.dart';
import 'package:kotoba_companion/protocol/text_models.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/state/transfer_slots.dart';
import 'package:kotoba_companion/state/chunk_downloader.dart';
import 'package:kotoba_companion/state/download_manager.dart';
import 'package:kotoba_companion/storage/chunk_store.dart';
import 'package:kotoba_companion/storage/stores.dart';
import 'package:shared_preferences/shared_preferences.dart';

String cid(int i) => 'chunk-${i.toString().padLeft(5, '0')}';

StreamChunk ch(int i, {bool skipped = false, String? hash}) => StreamChunk(
  id: cid(i),
  index: i,
  sentenceIds: ['s$i'],
  textLength: 100,
  skipped: skipped,
  textHash: hash,
);

/// What part [i] sounds like in [voice] (so a test can tell voices apart).
int voiceByte(String voice, int i) => switch (voice) {
  'af' => 1 + i, // never 0: zeros are a damaged part
  'bf' => 100 + i,
  _ => 200 + i,
};

/// A desktop that synthesizes [ready] chunks and can be made to "finish" more.
class FakeDesktop implements DownloadApi {
  /// While set, fetching the chunk list waits for it.
  Completer<void>? holdSetup;
  FakeDesktop(this.chunks, {Set<int>? ready, this.position})
    : ready = ready ?? {};
  final List<StreamChunk> chunks;
  final Set<int> ready;
  final String? position;
  final fetched = <String>[];
  int synthesizeAllCalls = 0;

  /// The book is in the computer's queue (so `synthesis/all` adds nothing).
  bool queued = false;
  String voice = 'af';

  /// What [getDoc] says of the text; null: an older desktop.
  int? textVersion;
  String skips = '';
  bool gone = false;

  /// When set, [chunkAudio] waits for it (a part "in flight").
  Completer<void>? holdAudio;
  final prioritized = <List<String>>[];
  final prioritizedBackground = <bool>[];
  bool down = false;

  /// Requests left that time out (a busy link).
  int timeouts = 0;

  void _check() {
    if (down) throw const SocketException('down');
    if (timeouts > 0) {
      timeouts--;
      throw TimeoutException('busy');
    }
  }

  @override
  Future<DocSummary> getDoc(String docId) async {
    _check();
    if (gone) throw ApiException(404, 'none');
    return DocSummary(
      id: docId,
      title: 'Book',
      filename: 'b.epub',
      format: 'epub',
      status: 'ready',
      hasCover: false,
      engineId: 'kokoro',
      voiceId: voice,
      positionSentenceId: position,
      textVersion: textVersion,
      skips: skips,
    );
  }

  @override
  Future<List<StreamChunk>> getChunks(
    String docId, {
    void Function(List<TextChunk> chunks)? onText,
  }) async {
    _check();
    settingUp++;
    if (settingUp > mostSettingUp) mostSettingUp = settingUp;
    await Future<void>.delayed(const Duration(milliseconds: 10));
    await holdSetup?.future;
    settingUp--;
    if (textWithChunks) onText?.call(await getTextChunks(docId));
    return [...chunks]; // a list of its own, as over the wire
  }

  /// Books asking for their chunk list right now (shared across desktops
  /// through the statics, since each test book has its own fake).
  static int settingUp = 0;
  static int mostSettingUp = 0;

  /// Gives the text along with the chunk list, as the real one does.
  bool textWithChunks = false;

  int durationsCalls = 0;

  @override
  Future<List<double?>> getDurations(String d, String e, String v) async {
    _check();
    durationsCalls++;
    return [
      for (var i = 0; i < chunks.length; i++) ready.contains(i) ? 2.5 : null,
    ];
  }

  @override
  Future<SynthesisProgress> synthesisProgress(
    String d,
    String e,
    String v,
  ) async {
    _check();
    return SynthesisProgress(
      total: chunks.length,
      ready: ready.length,
      pending: chunks.length - ready.length,
    );
  }

  @override
  Future<bool?> synthesizeAll(String docId) async {
    _check();
    synthesizeAllCalls++;
    final added = !queued;
    queued = true;
    return added;
  }

  @override
  Future<void> prioritize(
    String docId,
    List<String> ids, {
    bool background = false,
  }) async {
    _check();
    prioritized.add(ids);
    prioritizedBackground.add(background);
  }

  @override
  Future<Uint8List?> chunkAudio(String d, String id, String e, String v) async {
    _check();
    final i = chunks.indexWhere((c) => c.id == id);
    if (!ready.contains(i)) return null;
    final h = holdAudio;
    if (h != null) await h.future;
    if (v != voice) return null;
    fetched.add(id);
    return Uint8List.fromList(List.filled(1000, voiceByte(v, i)));
  }

  @override
  Future<List<ChunkWord>?> chunkWords(
    String d,
    String id,
    String e,
    String v,
  ) async => const [ChunkWord(0, 1, 0, 5)];

  /// Serves `audio/bundle` (an older desktop doesn't).
  bool bundles = false;
  int bundleCalls = 0;
  void Function()? onBundle;

  /// Parts the computer gave up on (bundle answers `failed`).
  final gaveUp = <int>{};

  @override
  Future<bool> chunkBundle(
    String d,
    List<String> ids,
    String e,
    String v,
    void Function(BundlePart part) onPart, {
    bool Function()? cancelled,
  }) async {
    _check();
    if (!bundles) return false;
    bundleCalls++;
    onBundle?.call();
    for (final id in ids) {
      final i = chunks.indexWhere((c) => c.id == id);
      if (gaveUp.contains(i)) {
        onPart(BundlePart(id, 'failed', error: 'boom'));
      } else {
        final audio = await chunkAudio(d, id, e, v);
        onPart(
          audio == null
              ? BundlePart(id, 'pending')
              : BundlePart(
                  id,
                  'ready',
                  audio: audio,
                  meta: {
                    'text_hash': ?chunks[i].textHash,
                    'words': const [
                      {'s': 0, 'e': 1, 'char_start': 0, 'char_end': 5},
                    ],
                  },
                ),
        );
      }
      if (cancelled?.call() ?? false) break;
    }
    return true;
  }

  @override
  Future<List<TextChunk>> getTextChunks(String docId) async => [
    for (final c in chunks)
      TextChunk(id: c.id, index: c.index, text: 'text ${c.index}'),
  ];

  ReferenceText? reference;
  @override
  Future<ReferenceText?> getReferenceText(String docId) async => reference;
  @override
  Future<BookText> getBookText(String docId) async => const BookText();

  @override
  Future<Uint8List?> cover(String docId) async => null;

  @override
  Future<Uint8List?> docImage(String docId, String name) async => null;
}

Future<void> until(bool Function() ok, {int ms = 4000}) async {
  final end = DateTime.now().add(Duration(milliseconds: ms));
  while (!ok()) {
    if (DateTime.now().isAfter(end)) fail('timed out');
    await Future<void>.delayed(const Duration(milliseconds: 10));
  }
}

/// A store whose first [saveChunk] waits for [release].
class HeldStore extends ChunkStore {
  HeldStore(super.root);
  final release = Completer<void>();
  bool waiting = false;
  int saves = 0;

  @override
  Future<int> saveChunk(
    String docId,
    String chunkId, {
    required Uint8List opus,
    required double? durationS,
    List<ChunkWord>? words,
  }) async {
    saves++;
    waiting = true;
    await release.future;
    return super.saveChunk(
      docId,
      chunkId,
      opus: opus,
      durationS: durationS,
      words: words,
    );
  }
}

/// A store whose disk can be "full".
class FullableStore extends ChunkStore {
  FullableStore(super.root);
  bool full = false;

  @override
  Future<int> saveChunk(
    String docId,
    String chunkId, {
    required Uint8List opus,
    required double? durationS,
    List<ChunkWord>? words,
  }) {
    if (full) {
      throw const FileSystemException(
        'writeFrom failed',
        '/data/x.tmp',
        OSError('No space left on device', 28),
      );
    }
    return super.saveChunk(
      docId,
      chunkId,
      opus: opus,
      durationS: durationS,
      words: words,
    );
  }
}

/// Counts full-folder scans and book.json writes.
class _CountingStore extends ChunkStore {
  _CountingStore(super.root);
  int scans = 0;
  int manifestWrites = 0;
  int listings = 0;

  @override
  Future<Set<String>> savedIds(String docId) {
    listings++;
    return super.savedIds(docId);
  }

  @override
  Future<int> sizeBytes(String docId) {
    scans++;
    return super.sizeBytes(docId);
  }

  @override
  Future<void> writeManifest(BookManifest m, {String? folder}) {
    manifestWrites++;
    return super.writeManifest(m, folder: folder);
  }
}

void main() {
  late Directory tmp;
  late ChunkStore store;
  setUp(() {
    tmp = Directory.systemTemp.createTempSync('kotoba_chunks');
    store = ChunkStore(tmp);
  });

  // dispose() stops a downloader without waiting, and stop() starts a last
  // manifest save; a test that ends with dispose() can leave that write
  // landing while the folder is deleted ("Directory not empty" on CI).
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

  BookDownloader downloader(FakeDesktop d, {String id = 'doc1'}) =>
      BookDownloader(
        docId: id,
        title: 'Book',
        store: store,
        api: () => d.down ? null : d,
        poll: const Duration(milliseconds: 20),
        pollMax: const Duration(milliseconds: 160),
        retry: const Duration(milliseconds: 20),
        batch: 3,
      );

  group('progress text', () {
    test('saved, size and what the computer is still doing', () {
      const p = ChunkProgress(
        saved: 1240,
        total: 5510,
        bytes: 210 * 1024 * 1024,
        preparing: 3100,
      );
      expect(chunkProgressText(p), '210 MB · your computer is 43% done');
    });

    test('speed and time left only while transferring', () {
      const p = ChunkProgress(
        saved: 10,
        total: 100,
        bytes: 1000000,
        preparing: 0,
        bytesPerSecond: 1.2 * 1024 * 1024,
        readyToFetch: 90,
        avgChunkBytes: 100000,
      );
      final t = chunkProgressText(p);
      expect(t, contains('1.2 MB/s'));
      expect(t, contains('left'));
      expect(t, isNot(contains('your computer is')));
      expect(
        timeLeftText(const Duration(seconds: 20)),
        'less than a minute left',
      );
      expect(timeLeftText(const Duration(minutes: 3)), 'about 3 min left');
      expect(
        timeLeftText(const Duration(minutes: 130)),
        'about 2 h 10 min left',
      );
    });

    test('no time estimate while the computer is still preparing', () {
      const p = ChunkProgress(
        saved: 10,
        total: 100,
        bytes: 1000000,
        preparing: 50,
        bytesPerSecond: 1.2 * 1024 * 1024,
        readyToFetch: 40,
        avgChunkBytes: 100000,
      );
      final t = chunkProgressText(p);
      expect(t, contains('MB/s'));
      expect(t, isNot(contains('left')));
    });

    test('hint drops "keeps going" unless it does', () {
      expect(bookDownloadHint(keepsGoing: true), contains('keeps going'));
      final h = bookDownloadHint(keepsGoing: false);
      expect(h, isNot(contains('keeps going')));
      expect(h, contains('plays without a connection'));
    });

    test('notification text says how much is saved', () {
      const p = ChunkProgress(saved: 1773, total: 9394, bytes: 0, preparing: 0);
      expect(keepAliveText('Native Nations', p), 'Saving Native Nations · 18%');
    });

    test('speed meter averages over its window', () {
      final m = SpeedMeter(window: const Duration(seconds: 10));
      final t0 = DateTime(2026);
      m.add(1000, t0);
      m.add(1000, t0.add(const Duration(seconds: 1)));
      m.add(1000, t0.add(const Duration(seconds: 2)));
      expect(m.rate(t0.add(const Duration(seconds: 2))), closeTo(1500, 1));
      expect(m.rate(t0.add(const Duration(minutes: 5))), isNull);
    });
  });

  group('BookDownloader', () {
    test('fetch order starts at the listener and skips skipped chunks', () {
      final chunks = [for (var i = 0; i < 6; i++) ch(i, skipped: i == 4)];
      expect(BookDownloader.fetchOrder(chunks, 3).map((c) => c.index), [
        3,
        5,
        0,
        1,
        2,
      ]);
    });

    test(
      'pulls ready parts nearest the position first, never skipped ones',
      () async {
        final chunks = [for (var i = 0; i < 6; i++) ch(i, skipped: i == 4)];
        final d = FakeDesktop(
          chunks,
          ready: {0, 1, 2, 3, 4, 5},
          position: 's3',
        );
        final b = downloader(d)..start();
        await until(() => b.isComplete);
        expect(d.fetched, [cid(3), cid(5), cid(0), cid(1), cid(2)]);
        expect(b.progress.saved, 5);
        expect(b.progress.total, 5);
        expect(d.synthesizeAllCalls, 1);
        expect(store.hasOpus('doc1', cid(4)), false);
        // word timings and duration land next to the audio
        expect(await store.readWords('doc1', cid(3)), isNotEmpty);
        expect((await store.readMeta('doc1', cid(3)))!.durationS, 2.5);
        b.dispose();
      },
    );

    test(
      'a waiting book looks less often while nothing new is ready',
      () async {
        final chunks = [for (var i = 0; i < 3; i++) ch(i)];
        final d = FakeDesktop(chunks, ready: {0});
        final b = BookDownloader(
          docId: 'doc1',
          title: 'Book',
          store: store,
          api: () => d,
          poll: const Duration(milliseconds: 10),
          pollMax: const Duration(milliseconds: 80),
          retry: const Duration(milliseconds: 10),
          batch: 3,
        )..start();
        await until(() => b.status == BookDownloadStatus.waiting);
        final before = d.durationsCalls;
        await Future<void>.delayed(const Duration(milliseconds: 800));
        // Every 10 ms that would be ~80 looks; backing off (10, 20, 40, then
        // 80 ms) it is about 12.
        expect(d.durationsCalls - before, lessThan(25));
        // A part that becomes ready is still picked up, within pollMax.
        d.ready.addAll({1, 2});
        await until(() => b.isComplete, ms: 1000);
        b.dispose();
      },
    );

    test('takes parts as the computer finishes them', () async {
      final chunks = [for (var i = 0; i < 4; i++) ch(i)];
      final d = FakeDesktop(chunks, ready: {0});
      final b = downloader(d)..start();
      await until(() => b.progress.saved == 1);
      // The cycle that saved it ends a moment later (a race on a busy box).
      await until(() => b.status == BookDownloadStatus.waiting);
      expect(b.progress.preparing, 3);
      // the parts the computer has not made are requested, in order
      expect(d.prioritized.first, [cid(1), cid(2), cid(3)]);
      expect(d.prioritizedBackground.first, isTrue);
      d.ready.addAll({1, 2});
      await until(() => b.progress.saved == 3);
      expect(b.progress.preparing, 1);
      expect(b.isComplete, false);
      d.ready.add(3);
      await until(() => b.isComplete);
      expect(d.fetched, [cid(0), cid(1), cid(2), cid(3)]);
      b.dispose();
    });

    test(
      'resumes after a restart: saved parts are not fetched again',
      () async {
        final chunks = [for (var i = 0; i < 5; i++) ch(i)];
        final d = FakeDesktop(chunks, ready: {0, 1, 2});
        final first = downloader(d)..start();
        await until(() => first.progress.saved == 3);
        first.dispose();
        d.fetched.clear();

        d.ready.addAll({3, 4});
        final second = downloader(d)..start(); // "after an app restart"
        await until(() => second.isComplete);
        expect(d.fetched, [cid(3), cid(4)]);
        expect(second.progress.saved, 5);
        expect(second.progress.bytes, greaterThan(5000));
        second.dispose();
      },
    );

    test('waits offline and carries on when the connection is back', () async {
      final chunks = [for (var i = 0; i < 3; i++) ch(i)];
      final d = FakeDesktop(chunks, ready: {0, 1, 2})..down = true;
      final b = downloader(d)..start();
      await until(() => b.status == BookDownloadStatus.offline);
      expect(b.progress.saved, 0);
      d.down = false;
      b.connectionChanged();
      await until(() => b.isComplete);
      expect(b.progress.saved, 3);
      b.dispose();
    });

    test(
      'a computer that fails mid-batch is retried, not given up on',
      () async {
        final chunks = [for (var i = 0; i < 4; i++) ch(i)];
        final d = FakeDesktop(chunks, ready: {0, 1, 2, 3});
        final b = downloader(d)..start();
        await until(() => b.progress.saved >= 1);
        d.down = true;
        await Future<void>.delayed(const Duration(milliseconds: 60));
        d.down = false;
        await until(() => b.isComplete);
        expect(b.progress.saved, 4);
        await b.stop();
        b.dispose();
      },
    );

    test(
      'stop(discard) does not wait for the network, and writes nothing after',
      () async {
        // Waiting for requests still out to the computer made one "Delete
        // download" take a minute on a busy computer (stress test).
        final chunks = [for (var i = 0; i < 3; i++) ch(i)];
        final d = FakeDesktop(chunks, ready: {0, 1, 2});
        final hold = d.holdAudio = Completer<void>();
        final b = downloader(d)..start();
        await until(() => b.status == BookDownloadStatus.transferring);
        var stopped = false;
        final s = b.stop(discard: true).then((_) => stopped = true);
        await Future<void>.delayed(const Duration(milliseconds: 30));
        expect(stopped, isTrue);
        await s;
        await store.deleteBook('doc1');
        hold.complete(); // the part arrives after the deletion
        b.dispose();
        await Future<void>.delayed(const Duration(milliseconds: 60));
        expect(store.bookDir('doc1').existsSync(), isFalse);
        expect(store.hasBook('doc1'), isFalse);
      },
    );

    test('stop waits for a save already under way', () async {
      final held = HeldStore(Directory(store.baseDir.path));
      final chunks = [for (var i = 0; i < 2; i++) ch(i)];
      final d = FakeDesktop(chunks, ready: {0, 1});
      final b = BookDownloader(
        docId: 'doc1',
        title: 'Book',
        store: held,
        api: () => d,
        concurrency: 1,
        poll: const Duration(milliseconds: 20),
        pollMax: const Duration(milliseconds: 160),
        retry: const Duration(milliseconds: 20),
      )..start();
      await until(() => held.waiting);
      var stopped = false;
      final s = b.stop(discard: true).then((_) => stopped = true);
      await Future<void>.delayed(const Duration(milliseconds: 30));
      expect(stopped, isFalse); // a write on disk is waited for
      held.release.complete();
      await s;
      expect(held.saves, 1); // and no other one started
      b.dispose();
    });

    test('remembers whether it put the book in the queue', () async {
      final chunks = [for (var i = 0; i < 2; i++) ch(i)];
      final mine = FakeDesktop(chunks, ready: {0});
      var saved = 0;
      final b = BookDownloader(
        docId: 'doc1',
        title: 'Book',
        store: store,
        api: () => mine,
        poll: const Duration(milliseconds: 20),
        pollMax: const Duration(milliseconds: 160),
        onQueuedByPhone: () => saved++,
      )..start();
      await until(() => b.progress.saved == 1);
      expect(b.queuedByPhone, isTrue);
      expect(saved, 1);
      await b.stop();
      b.dispose();

      final theirs = FakeDesktop(chunks, ready: {0})..queued = true;
      final c = downloader(theirs, id: 'doc2')..start();
      await until(() => c.progress.saved == 1);
      expect(c.queuedByPhone, isFalse);
      c.dispose();
    });

    test('a new voice on the computer is downloaded in full', () async {
      final chunks = [for (var i = 0; i < 3; i++) ch(i)];
      final d = FakeDesktop(chunks, ready: {0});
      final b = downloader(d)..start();
      await until(() => b.progress.saved == 1);
      expect(b.doc!.voiceId, 'af');

      d.voice = 'bf';
      d.fetched.clear();
      d.ready.addAll({1, 2});
      await until(() => b.isComplete);
      expect(b.doc!.voiceId, 'bf');
      expect(d.fetched.toSet(), {cid(0), cid(1), cid(2)}); // 0 fetched again
      expect((await store.manifest('doc1'))!.voiceId, 'bf');
      b.dispose();
    });

    test(
      'a complete book whose voice changed on the computer comes again',
      () async {
        final chunks = [for (var i = 0; i < 3; i++) ch(i)];
        final d = FakeDesktop(chunks, ready: {0, 1, 2});
        final b = downloader(d)..start();
        await until(() => b.isComplete);
        await Future<void>.delayed(const Duration(milliseconds: 20));

        // Same voice: nothing to do, the computer isn't asked.
        d.fetched.clear();
        expect(await b.voiceOnComputer('kokoro', 'af'), isFalse);
        expect(await b.voiceOnComputer(null, null), isFalse);
        expect(b.isComplete, isTrue);

        d.voice = 'bf';
        expect(await b.voiceOnComputer('kokoro', 'bf'), isTrue);
        expect(b.isComplete, isFalse);
        await until(() => b.isComplete);
        expect(b.doc!.voiceId, 'bf');
        expect(d.fetched.toSet(), {cid(0), cid(1), cid(2)});
        expect(b.progress.saved, 3);
        expect(b.progress.total, 3);
        await b.stop();
        expect((await store.manifest('doc1'))!.voiceId, 'bf');
        expect(await store.savedIds('doc1'), {cid(0), cid(1), cid(2)});
        b.dispose();
      },
    );

    test(
      'a complete book restored at app start notices a new voice too',
      () async {
        final chunks = [for (var i = 0; i < 3; i++) ch(i)];
        final d = FakeDesktop(chunks, ready: {0, 1, 2});
        final b = downloader(d)..start();
        await until(() => b.isComplete);
        await b.stop();
        b.dispose();

        // App restart: restored from the size cache, complete, no look at
        // the computer.
        final again = downloader(d)..start();
        await until(() => again.isComplete);
        d.fetched.clear();
        d.voice = 'bf';
        expect(await again.voiceOnComputer('kokoro', 'bf'), isTrue);
        await until(() => again.isComplete && again.doc!.voiceId == 'bf');
        expect(d.fetched.toSet(), {cid(0), cid(1), cid(2)});
        again.dispose();
      },
    );

    test('a book still downloading leaves the voice to its own loop', () async {
      final chunks = [for (var i = 0; i < 3; i++) ch(i)];
      final d = FakeDesktop(chunks, ready: {0});
      final b = downloader(d)..start();
      await until(() => b.progress.saved == 1);
      expect(await b.voiceOnComputer('kokoro', 'bf'), isFalse);
      b.dispose();
    });

    test(
      'a complete book lets go of its chunk list, which stays on disk',
      () async {
        final chunks = [for (var i = 0; i < 3; i++) ch(i)];
        final d = FakeDesktop(chunks, ready: {0, 1, 2});
        final b = downloader(d)..start();
        await until(() => b.isComplete);
        expect(b.manifest, isNull);
        expect(b.doc!.title, 'Book');
        expect(b.doc!.voiceId, 'af');
        final m = await b.readManifest();
        expect(m!.chunks.length, 3);
        expect(m.durations.length, 3);

        // Pausing it does nothing (running it again would start it over).
        b.pause();
        expect(b.isComplete, isTrue);
        b.dispose();

        // Restored after an app restart: complete, and no list held either.
        final again = downloader(d);
        await again.restorePaused();
        expect(again.isComplete, isTrue);
        expect(again.manifest, isNull);
        expect(again.doc!.voiceId, 'af');
        again.dispose();
      },
    );

    test(
      'a book waiting on the computer lets go of its list meanwhile',
      () async {
        final chunks = [for (var i = 0; i < 4; i++) ch(i)];
        final d = FakeDesktop(chunks, ready: {0});
        final b = downloader(d)..start();
        await until(() => b.status == BookDownloadStatus.waiting);
        expect(b.manifest, isNull);
        expect(b.doc!.voiceId, 'af');
        expect(b.progress.saved, 1);

        // The next look reads it back and carries on from what is saved.
        d.fetched.clear();
        d.ready.addAll({1, 2, 3});
        await until(() => b.isComplete);
        expect(d.fetched.toSet(), {cid(1), cid(2), cid(3)});
        await b.stop(); // its last book.json write is done
        expect((await store.manifest('doc1'))!.durations.length, 4);
        b.dispose();
      },
    );

    test('pause stops fetching, resume continues', () async {
      final chunks = [for (var i = 0; i < 4; i++) ch(i)];
      final d = FakeDesktop(chunks, ready: {0});
      final b = downloader(d)..start();
      await until(() => b.progress.saved == 1);
      b.pause();
      d.ready.addAll({1, 2, 3});
      await Future<void>.delayed(const Duration(milliseconds: 120));
      expect(b.progress.saved, 1);
      expect(b.status, BookDownloadStatus.paused);
      b.resume();
      await until(() => b.isComplete);
      b.dispose();
    });

    test(
      'paused in the middle of a look: stays paused, keeps no slot',
      () async {
        final d = FakeDesktop([ch(0), ch(1)], ready: {0, 1})
          ..holdSetup = Completer<void>();
        final slots = TransferSlots(max: 1);
        final b = BookDownloader(
          docId: 'doc1',
          title: 'Book',
          store: store,
          api: () => d,
          slots: slots,
          poll: const Duration(milliseconds: 20),
          retry: const Duration(milliseconds: 20),
        )..start();
        await until(() => FakeDesktop.settingUp == 1);
        b.pause();
        final seen = <BookDownloadStatus>{};
        b.addListener(() => seen.add(b.status));
        d.holdSetup!.complete();
        await Future<void>.delayed(const Duration(milliseconds: 150));
        expect(seen.difference({BookDownloadStatus.paused}), isEmpty);
        expect(b.status, BookDownloadStatus.paused);
        expect(slots.active, 0);
        b.resume();
        await until(() => b.isComplete);
        b.dispose();
      },
    );

    test('deleted on the computer: stops, and says why', () async {
      final d = FakeDesktop([ch(0), ch(1)], ready: {0});
      var stopped = 0;
      final b = BookDownloader(
        docId: 'doc1',
        title: 'Book',
        store: store,
        api: () => d,
        poll: const Duration(milliseconds: 20),
        onStale: () => stopped++,
      )..start();
      await until(() => b.progress.saved == 1);
      d.gone = true;
      await until(() => stopped == 1);
      expect(b.goneFromComputer, isTrue);
      expect(b.progress.saved, 1);
      b.dispose();
    });
  });

  group('the text changes on the computer', () {
    FakeDesktop desktop(Set<int> ready) => FakeDesktop([
      for (var i = 0; i < 4; i++) ch(i, hash: 'old$i'),
    ], ready: ready)..textVersion = 1;

    /// Part 1 reads something else now, just as long.
    void change(FakeDesktop d) {
      d.fetched.clear();
      d.chunks[1] = ch(1, hash: 'new1');
      d.textVersion = 2;
    }

    test('halfway: only the part that changed comes again', () async {
      final d = desktop({0, 1});
      final b = downloader(d)..start();
      await until(() => b.progress.saved == 2);
      change(d);
      d.ready.addAll({2, 3});
      await until(() => b.isComplete);
      expect(d.fetched.toSet(), {cid(1), cid(2), cid(3)});
      expect((await b.readManifest())!.chunks[1].textHash, 'new1');
      b.dispose();
    });

    test('a complete book gets it, and plays the old one until then', () async {
      final d = desktop({0, 1, 2, 3});
      final b = downloader(d)..start();
      await until(() => b.isComplete);
      await until(() => b.textVersion == 1);
      change(d);
      d.ready.remove(1);
      expect(await b.textOnComputer(await d.getDoc('doc1')), isTrue);
      await until(() => b.status == BookDownloadStatus.waiting);
      expect(b.replacing, isTrue);
      expect(b.replacingVoice, isFalse); // it isn't "the new voice"
      expect(await store.readOpus('doc1', cid(1)), isNotNull);
      d.ready.add(1);
      await until(() => b.isComplete);
      expect((await b.readManifest())!.chunks[1].textHash, 'new1');
      await until(() => b.textVersion == 2);
      // And that was it.
      expect(await b.textOnComputer(await d.getDoc('doc1')), isFalse);
      b.dispose();
    });

    test('parts no longer left out come too, also after a restart', () async {
      final d = desktop({0, 1, 2, 3})..skips = 'skip_references';
      d.chunks[3] = ch(3, skipped: true, hash: 'old3');
      var b = downloader(d)..start();
      await until(() => b.isComplete);
      expect(b.progress.total, 3);
      await b.stop();
      b = downloader(d)..start();
      await until(() => b.isComplete);
      d
        ..fetched.clear()
        ..skips = ''
        ..chunks[3] = ch(3, hash: 'old3');
      expect(await b.textOnComputer(await d.getDoc('doc1')), isTrue);
      await until(() => b.isComplete && b.progress.total == 4);
      expect(d.fetched, [cid(3)]);
      b.dispose();
    });
  });

  group('requests the computer never got fall off', () {
    var clock = DateTime(2026, 12, 1);
    BookDownloader aged(
      FakeDesktop d,
      DateTime requestedAt,
      void Function() f, {
      bool reached = false,
    }) => BookDownloader(
      docId: 'doc1',
      title: 'Book',
      store: store,
      api: () => d.down ? null : d,
      poll: const Duration(milliseconds: 20),
      pollMax: const Duration(milliseconds: 160),
      retry: const Duration(milliseconds: 20),
      batch: 3,
      requestedAt: requestedAt,
      reached: reached,
      onStale: f,
      now: () => clock,
    );

    setUp(() => clock = DateTime(2026, 12, 1));

    test('not connected for 24 hours: dropped, never sent', () async {
      final d = FakeDesktop([for (var i = 0; i < 3; i++) ch(i)])..down = true;
      var stale = 0;
      final b = aged(d, clock, () => stale++)..start();
      await until(() => b.status == BookDownloadStatus.offline);
      clock = clock.add(const Duration(hours: 23));
      await Future<void>.delayed(const Duration(milliseconds: 60));
      expect(stale, 0);
      clock = clock.add(const Duration(hours: 2));
      await until(() => stale == 1);
      d.down = false;
      await Future<void>.delayed(const Duration(milliseconds: 60));
      expect(d.synthesizeAllCalls, 0);
      b.dispose();
    });

    test('an old request found at app start is not sent', () async {
      final d = FakeDesktop([for (var i = 0; i < 3; i++) ch(i)]);
      var stale = 0;
      final b = aged(d, clock.subtract(const Duration(days: 3)), () {
        stale++;
      })..start();
      await until(() => stale == 1);
      expect(d.synthesizeAllCalls, 0);
      expect(d.fetched, isEmpty);
      b.dispose();
    });

    test('once the computer got it, it carries on however long', () async {
      final d = FakeDesktop([for (var i = 0; i < 3; i++) ch(i)], ready: {0});
      var stale = 0;
      final b = aged(d, clock, () => stale++)..start();
      await until(() => b.progress.saved == 1);
      expect(b.reached, isTrue);
      d.down = true;
      await until(() => b.status == BookDownloadStatus.offline);
      clock = clock.add(const Duration(days: 5));
      d.down = false;
      d.ready.addAll({1, 2});
      await until(() => b.isComplete);
      expect(stale, 0);
      b.dispose();
    });

    test('resume is a new request; paused is never dropped', () async {
      final d = FakeDesktop([for (var i = 0; i < 3; i++) ch(i)], ready: {0});
      var stale = 0;
      final b = aged(d, clock, () => stale++)..start();
      await until(() => b.progress.saved == 1);
      b.pause();
      clock = clock.add(const Duration(days: 5));
      await Future<void>.delayed(const Duration(milliseconds: 60));
      expect(stale, 0);
      d.down = true;
      b.resume();
      expect(b.requestedAt, clock);
      expect(b.reached, isFalse);
      clock = clock.add(const Duration(hours: 25));
      await until(() => stale == 1);
      b.dispose();
    });

    test('a complete book never falls off', () async {
      final d = FakeDesktop([for (var i = 0; i < 2; i++) ch(i)], ready: {0, 1});
      final first = downloader(d)..start();
      await until(() => first.isComplete);
      await first.stop();
      first.dispose();
      var stale = 0;
      final b = aged(d, clock.subtract(const Duration(days: 30)), () {
        stale++;
      })..start();
      await until(() => b.isComplete);
      await Future<void>.delayed(const Duration(milliseconds: 60));
      expect(stale, 0);
      b.dispose();
    });
  });

  test('the manager keeps when each download was asked for', () async {
    final d = FakeDesktop([for (var i = 0; i < 2; i++) ch(i)], ready: {0});
    for (final id in ['doc2', 'doc4']) {
      final first = downloader(d, id: id)..start();
      await until(() => first.progress.saved == 1);
      await first.stop(); // writes its book.json
      first.dispose();
    }
    SharedPreferences.setMockInitialValues({
      'chunk_books': jsonEncode([
        {
          'doc_id': 'doc1',
          'title': 'Book',
          'paused': true,
          'requested_at': '2026-11-02T10:00:00.000Z',
        },
        // saved before these were kept, with a chunk list: reached
        {'doc_id': 'doc2', 'title': 'Book', 'paused': true},
        // and without one: not
        {'doc_id': 'doc3', 'title': 'Book', 'paused': true},
        // an old request the computer never got, with a part saved
        {
          'doc_id': 'doc4',
          'title': 'Book',
          'requested_at': '2026-11-02T10:00:00.000Z',
        },
      ]),
    });
    final prefs = await SharedPreferences.getInstance();
    final app = AppState(
      desktopStore: DesktopStore(prefs),
      credentialStore: MemoryCredentialStore(),
    );
    addTearDown(app.dispose);
    final dm = DownloadManager(prefs: prefs, baseDir: tmp, app: app);
    addTearDown(() async {
      for (final b in dm.books.values) {
        await b.stop();
      }
      dm.dispose();
    });
    expect(dm.books['doc1']!.requestedAt, DateTime.utc(2026, 11, 2, 10));
    expect(dm.books['doc1']!.reached, isFalse);
    expect(dm.books['doc2']!.reached, isTrue);
    expect(dm.books['doc3']!.reached, isFalse);
    // Dropped request: paused, not deleted.
    await until(() => dm.isPaused('doc4'));
    expect(dm.books['doc4']!.status, BookDownloadStatus.paused);
    expect(store.hasOpus('doc4', cid(0)), isTrue);
    await dm.resumeBook('doc2');
    final saved = jsonDecode(prefs.getString('chunk_books')!) as List;
    final at = DateTime.parse(saved[1]['requested_at'] as String);
    expect(DateTime.now().difference(at).inMinutes, 0);
  });

  group('sent without preparing (#344)', () {
    test(
      'only the parts already made come, then it says so and waits',
      () async {
        final d = FakeDesktop(
          [for (var i = 0; i < 4; i++) ch(i)],
          ready: {0, 1},
        );
        var sent = 0;
        final b = BookDownloader(
          docId: 'doc1',
          title: 'Book',
          store: store,
          api: () => d,
          poll: const Duration(milliseconds: 20),
          pollMax: const Duration(milliseconds: 160),
          retry: const Duration(milliseconds: 20),
          batch: 3,
          prepare: false,
          onSentAll: () => sent++,
        )..start();
        await until(() => sent == 1);
        expect(d.fetched, [cid(0), cid(1)]);
        expect(d.synthesizeAllCalls, 0); // nothing asked of the computer
        expect(d.prioritized, isEmpty);
        expect(b.isComplete, isFalse);
        expect(b.status, BookDownloadStatus.waiting);
        await b.stop();
        b.dispose();
      },
    );
  });

  group('the phone library (#344)', () {
    Future<DownloadManager> manager(Map<String, Object> prefsValues) async {
      SharedPreferences.setMockInitialValues(prefsValues);
      final prefs = await SharedPreferences.getInstance();
      final app = AppState(
        desktopStore: DesktopStore(prefs),
        credentialStore: MemoryCredentialStore(),
      );
      addTearDown(app.dispose);
      final dm = DownloadManager(prefs: prefs, baseDir: tmp, app: app);
      addTearDown(() async {
        for (final b in dm.books.values) {
          await b.stop();
        }
        dm.dispose();
      });
      return dm;
    }

    test('after the update, what was downloaded or started stays', () async {
      final dm = await manager({
        'chunk_books': jsonEncode([
          {'doc_id': 'doc1', 'title': 'Saved', 'paused': true},
        ]),
        'player.pos.stream-doc2': jsonEncode({'ms': 4000}),
        'player.pos.stream-doc3': jsonEncode({'ms': 0}), // opened, no more
        'player.pos.stream-phone-x': jsonEncode({'ms': 4000}), // its own
      });
      expect(dm.library.ids, {'doc1', 'doc2'});
      expect(dm.library.doc('doc1')!.title, 'Saved');
      // Only once: a book taken out later does not come back.
      await dm.library.remove('doc1');
      final again = await manager({
        'chunk_books': jsonEncode([
          {'doc_id': 'doc1', 'title': 'Saved', 'paused': true},
        ]),
      });
      expect(again.library.ids, {'doc2'});
    });

    test(
      'Remove from this phone takes its parts and leaves the Library',
      () async {
        final d = FakeDesktop(
          [for (var i = 0; i < 2; i++) ch(i)],
          ready: {0, 1},
        );
        final b = downloader(d)..start();
        await until(() => b.isComplete);
        await b.stop();
        b.dispose();
        final dm = await manager({
          'chunk_books': jsonEncode([
            {'doc_id': 'doc1', 'title': 'Book', 'paused': true},
          ]),
        });
        expect(dm.library.contains('doc1'), isTrue);
        await dm.removeFromPhone('doc1');
        expect(dm.books, isEmpty);
        expect(dm.library.contains('doc1'), isFalse);
        expect(store.hasOpus('doc1', cid(0)), isFalse);
      },
    );
  });

  group('DownloadManager.noteLibrary', () {
    /// Two complete books on disk (doc1, doc2 paused), as an app start
    /// finds them.
    Future<DownloadManager> manager() async {
      final d = FakeDesktop([for (var i = 0; i < 2; i++) ch(i)], ready: {0, 1});
      for (final id in ['doc1', 'doc2']) {
        final b = downloader(d, id: id)..start();
        await until(() => b.isComplete);
        await b.stop();
        b.dispose();
      }
      SharedPreferences.setMockInitialValues({
        'chunk_books': jsonEncode([
          {'doc_id': 'doc1', 'title': 'Book'},
          {'doc_id': 'doc2', 'title': 'Book', 'paused': true},
        ]),
      });
      final prefs = await SharedPreferences.getInstance();
      final app = AppState(
        desktopStore: DesktopStore(prefs),
        credentialStore: MemoryCredentialStore(),
      );
      addTearDown(app.dispose);
      final dm = DownloadManager(prefs: prefs, baseDir: tmp, app: app);
      addTearDown(() async {
        for (final b in dm.books.values) {
          await b.stop();
        }
        dm.dispose();
      });
      await until(() => dm.books.values.every((b) => b.isComplete));
      return dm;
    }

    DocSummary listed(String id, String voice) => DocSummary(
      id: id,
      title: 'Book',
      filename: 'b.epub',
      format: 'epub',
      status: 'ready',
      hasCover: false,
      engineId: 'kokoro',
      voiceId: voice,
    );

    test(
      'a saved book in an old voice starts again; same voice stays',
      () async {
        final dm = await manager();
        await dm.noteLibrary([listed('doc1', 'af'), listed('other', 'bf')]);
        expect(dm.books['doc1']!.isComplete, isTrue);

        await dm.noteLibrary([listed('doc1', 'bf')]);
        expect(dm.books['doc1']!.isComplete, isFalse);
      },
    );

    test('a paused book is left alone', () async {
      final dm = await manager();
      await dm.noteLibrary([listed('doc2', 'bf')]);
      expect(dm.books['doc2']!.isComplete, isTrue);
    });
  });

  group('phone storage full', () {
    test(
      'shows storage full, no transport error, resumes when freed',
      () async {
        final fs = FullableStore(tmp)..full = true;
        final chunks = [for (var i = 0; i < 3; i++) ch(i)];
        final d = FakeDesktop(chunks, ready: {0, 1, 2});
        final errors = <Object>[];
        final b = BookDownloader(
          docId: 'doc1',
          title: 'Book',
          store: fs,
          api: () => d,
          onTransportError: errors.add,
          poll: const Duration(milliseconds: 20),
          pollMax: const Duration(milliseconds: 160),
          retry: const Duration(milliseconds: 20),
          storageRetry: const Duration(milliseconds: 30),
          batch: 3,
        )..start();
        await until(() => b.status == BookDownloadStatus.storageFull);
        await Future<void>.delayed(const Duration(milliseconds: 100));
        expect(b.status, BookDownloadStatus.storageFull);
        expect(b.isActive, true);
        expect(errors, isEmpty);
        expect(b.progress.saved, 0);

        fs.full = false;
        await until(() => b.isComplete);
        expect(b.progress.saved, 3);
        expect(errors, isEmpty);
        b.dispose();
      },
    );

    test('isOutOfSpace recognises ENOSPC and the message', () {
      expect(
        isOutOfSpace(const FileSystemException('x', 'p', OSError('', 28))),
        true,
      );
      expect(
        isOutOfSpace(const FileSystemException('No space left on device', 'p')),
        true,
      );
      expect(isOutOfSpace(const FileSystemException('denied', 'p')), false);
      expect(isOutOfSpace(StateError('x')), false);
    });

    test('texts and notification say so', () {
      const p = ChunkProgress(saved: 1, total: 3, bytes: 0, preparing: 0);
      expect(
        keepAliveText('Book', p, storageFull: true),
        'Phone storage is full · Book',
      );
      expect(storageFullText, contains('Free up space'));
    });

    test('restoring a book folder deletes stale .tmp files', () async {
      final chunks = [for (var i = 0; i < 3; i++) ch(i)];
      final d = FakeDesktop(chunks, ready: {0, 1});
      final first = downloader(d)..start();
      await until(() => first.progress.saved == 2);
      await first.stop();
      first.dispose();
      final stale = File('${store.bookDir('doc1').path}/chunk-00001.opus.tmp')
        ..writeAsBytesSync([1, 2, 3]);
      final picture = File('${store.bookDir('doc1').path}/images/a.png.tmp')
        ..createSync(recursive: true);
      final b = downloader(d);
      await b.restorePaused();
      expect(stale.existsSync(), false);
      expect(picture.existsSync(), false);
      expect(b.progress.saved, 2);
      b.dispose();
    });
  });

  group('at most N books at once', () {
    test('the rest are queued, and every book still finishes', () async {
      final slots = TransferSlots(max: 2);
      final books = <BookDownloader>[];
      var most = 0;
      void count() {
        final n = books
            .where((b) => b.status == BookDownloadStatus.transferring)
            .length;
        if (n > most) most = n;
      }

      for (var i = 0; i < 5; i++) {
        final chunks = [for (var j = 0; j < 6; j++) ch(j)];
        final d = FakeDesktop(chunks, ready: {0, 1, 2, 3, 4, 5});
        final b = BookDownloader(
          docId: 'doc$i',
          title: 'Book $i',
          store: store,
          api: () => d,
          poll: const Duration(milliseconds: 20),
          pollMax: const Duration(milliseconds: 160),
          retry: const Duration(milliseconds: 20),
          batch: 2,
          slots: slots,
        )..addListener(count);
        books.add(b);
      }
      FakeDesktop.mostSettingUp = 0;
      for (final b in books) {
        b.start();
      }
      await until(
        () => books.any((b) => b.status == BookDownloadStatus.queued),
      );
      await until(() => books.every((b) => b.isComplete));
      expect(most, lessThanOrEqualTo(2));
      // Setting up (the chunk list) waits for a turn too.
      expect(FakeDesktop.mostSettingUp, lessThanOrEqualTo(2));
      expect(slots.active, 0);
      expect(slots.queued, 0);
      for (final b in books) {
        b.dispose();
      }
    });

    test('a book waiting on the computer gives its slot away', () async {
      final slots = TransferSlots(max: 1);
      final slow = FakeDesktop([for (var j = 0; j < 4; j++) ch(j)], ready: {0});
      final fast = FakeDesktop(
        [for (var j = 0; j < 3; j++) ch(j)],
        ready: {0, 1, 2},
      );
      BookDownloader mk(String id, FakeDesktop d) => BookDownloader(
        docId: id,
        title: id,
        store: store,
        api: () => d,
        poll: const Duration(milliseconds: 20),
        pollMax: const Duration(milliseconds: 160),
        retry: const Duration(milliseconds: 20),
        batch: 3,
        slots: slots,
      );
      final a = mk('slow', slow)..start();
      await until(() => a.status == BookDownloadStatus.waiting);
      final b = mk('fast', fast)..start();
      await until(() => b.isComplete); // not stuck behind the waiting book
      // (It may be in line for a turn right then: its setup fails against
      // this fake, and is tried again at each look.)
      await until(() => a.status == BookDownloadStatus.waiting);
      a.dispose();
      b.dispose();
    });

    test('a book setting up says so, not "queued"', () async {
      final slots = TransferSlots(max: 1);
      final hold = Completer<void>();
      final a = FakeDesktop([ch(0)], ready: {0})..holdSetup = hold;
      final b = FakeDesktop([ch(0)], ready: {0});
      BookDownloader mk(String id, FakeDesktop d) => BookDownloader(
        docId: id,
        title: id,
        store: store,
        api: () => d,
        poll: const Duration(milliseconds: 20),
        pollMax: const Duration(milliseconds: 160),
        retry: const Duration(milliseconds: 20),
        slots: slots,
      );
      final first = mk('a', a)..start();
      await until(() => first.status == BookDownloadStatus.settingUp);
      final second = mk('b', b)..start();
      await until(() => second.status == BookDownloadStatus.queued);
      expect(first.status, BookDownloadStatus.settingUp); // still held
      expect(first.isActive, isTrue);
      hold.complete();
      await until(() => first.isComplete && second.isComplete);
      first.dispose();
      second.dispose();
    });

    test('pausing a queued book takes it out of line', () async {
      final slots = TransferSlots(max: 1);
      final d1 = FakeDesktop([ch(0), ch(1)], ready: {0, 1})
        ..holdAudio = Completer<void>();
      final d2 = FakeDesktop([ch(0)], ready: {0});
      BookDownloader mk(String id, FakeDesktop d) => BookDownloader(
        docId: id,
        title: id,
        store: store,
        api: () => d,
        poll: const Duration(milliseconds: 20),
        pollMax: const Duration(milliseconds: 160),
        retry: const Duration(milliseconds: 20),
        slots: slots,
      );
      final a = mk('a', d1)..start();
      await until(() => a.status == BookDownloadStatus.transferring);
      final b = mk('b', d2)..start();
      await until(() => b.status == BookDownloadStatus.queued);
      expect(slots.placeInLine(b), 1);
      b.pause();
      expect(slots.placeInLine(b), isNull);
      await Future<void>.delayed(const Duration(milliseconds: 60));
      expect(b.status, BookDownloadStatus.paused);
      d1.holdAudio!.complete();
      await until(() => a.isComplete);
      b.resume();
      await until(() => b.isComplete);
      a.dispose();
      b.dispose();
    });
  });

  group('bundles (many parts per request)', () {
    test('fetches the whole book in a few requests', () async {
      final chunks = [for (var i = 0; i < 10; i++) ch(i)];
      final d = FakeDesktop(chunks, ready: {for (var i = 0; i < 10; i++) i})
        ..bundles = true;
      final b = BookDownloader(
        docId: 'doc1',
        title: 'Book',
        store: store,
        api: () => d,
        poll: const Duration(milliseconds: 20),
        pollMax: const Duration(milliseconds: 160),
        retry: const Duration(milliseconds: 20),
        batch: 4,
      )..start();
      await until(() => b.isComplete);
      expect(d.bundleCalls, 3); // 4 + 4 + 2
      // Back to back: the list is looked at once for all three requests
      // (plus once more to find nothing left).
      expect(d.durationsCalls, 2);
      expect(d.fetched.toSet(), {for (final c in chunks) c.id});
      for (final c in chunks) {
        expect(store.hasOpus('doc1', c.id), true);
      }
      final words = await store.readWords('doc1', cid(0));
      expect(words, isNotNull);
      b.dispose();
    });

    test('looks at the list again after relook, mid-way', () async {
      final chunks = [for (var i = 0; i < 10; i++) ch(i)];
      final d = FakeDesktop(chunks, ready: {for (var i = 0; i < 10; i++) i})
        ..bundles = true;
      var clock = DateTime(2026, 12, 1);
      // Each request takes "10 s"; relook is 15 s, so the list is looked at
      // again after every second request.
      d.onBundle = () => clock = clock.add(const Duration(seconds: 10));
      final b = BookDownloader(
        docId: 'doc1',
        title: 'Book',
        store: store,
        api: () => d,
        poll: const Duration(milliseconds: 20),
        pollMax: const Duration(milliseconds: 160),
        retry: const Duration(milliseconds: 20),
        batch: 2,
        relook: const Duration(seconds: 15),
        now: () => clock,
      )..start();
      await until(() => b.isComplete);
      expect(d.bundleCalls, 5);
      expect(d.durationsCalls, 4); // before requests 1, 3, 5, then done
      b.dispose();
    });

    test('failed parts the computer made later still come', () async {
      final d =
          FakeDesktop([for (var i = 0; i < 4; i++) ch(i)], ready: {0, 1, 2, 3})
            ..bundles = true
            ..gaveUp.add(3);
      final b = downloader(d)..start();
      await until(() => b.isComplete);
      expect(b.failedParts, 1);
      DocSummary listed(String? made) => DocSummary(
        id: 'doc1',
        title: 'Book',
        filename: 'b.epub',
        format: 'epub',
        status: 'ready',
        hasCover: false,
        engineId: 'kokoro',
        voiceId: 'af',
        preparedAt: made,
      );
      expect(await b.missingOnComputer(listed(null)), isFalse);
      d.gaveUp.clear();
      expect(await b.missingOnComputer(listed('2026-12-29')), isTrue);
      await until(() => b.isComplete && b.progress.total == 4);
      expect(b.failedParts, 0);
      expect(await b.missingOnComputer(listed('2026-12-30')), isFalse);
      b.dispose();
    });

    test('pending parts wait, failed ones are given up on', () async {
      final chunks = [for (var i = 0; i < 4; i++) ch(i)];
      final d = FakeDesktop(chunks, ready: {0, 1})
        ..bundles = true
        ..gaveUp.add(3);
      final b = BookDownloader(
        docId: 'doc1',
        title: 'Book',
        store: store,
        api: () => d,
        poll: const Duration(milliseconds: 20),
        pollMax: const Duration(milliseconds: 160),
        retry: const Duration(milliseconds: 20),
      )..start();
      await until(() => b.progress.saved == 2);
      expect(b.isComplete, false);
      d.ready.addAll({2, 3});
      await until(() => b.isComplete);
      expect(b.failedParts, 1);
      expect(store.hasOpus('doc1', cid(3)), false);
      b.dispose();
    });

    test('an older desktop without bundles is fetched part by part', () async {
      final chunks = [for (var i = 0; i < 3; i++) ch(i)];
      final d = FakeDesktop(chunks, ready: {0, 1, 2}); // bundles = false
      final b = BookDownloader(
        docId: 'doc1',
        title: 'Book',
        store: store,
        api: () => d,
        poll: const Duration(milliseconds: 20),
        pollMax: const Duration(milliseconds: 160),
        retry: const Duration(milliseconds: 20),
      )..start();
      await until(() => b.isComplete);
      expect(d.bundleCalls, 0);
      expect(d.fetched.length, 3);
      b.dispose();
    });
  });

  group('BundleParser', () {
    List<int> frame(Map<String, Object?> head, List<int> audio, String meta) {
      final m = utf8.encode(meta);
      final h = utf8.encode(
        jsonEncode({...head, 'audio': audio.length, 'meta': m.length}),
      );
      final n = ByteData(4)..setUint32(0, h.length);
      return [...n.buffer.asUint8List(), ...h, ...audio, ...m];
    }

    test('splits parts however the bytes arrive', () {
      final wire = [
        ...frame({'id': 'a', 'status': 'ready'}, [1, 2, 3], '{"words":[]}'),
        ...frame({'id': 'b', 'status': 'pending'}, [], ''),
        ...frame({'id': 'c', 'status': 'failed', 'error': 'x'}, [], ''),
      ];
      for (final step in [1, 2, 5, 7, wire.length]) {
        final p = BundleParser();
        final got = <BundlePart>[];
        for (var i = 0; i < wire.length; i += step) {
          got.addAll(
            p.add(
              wire.sublist(i, i + step > wire.length ? wire.length : i + step),
            ),
          );
        }
        p.close();
        expect(got.map((x) => x.id), ['a', 'b', 'c'], reason: 'step $step');
        expect(got[0].ready, true);
        expect(got[0].audio, [1, 2, 3]);
        expect(got[0].meta, {'words': []});
        expect(got[1].ready, false);
        expect(got[2].failed, true);
        expect(got[2].error, 'x');
      }
    });

    test('a stream cut off mid-part is an error', () {
      final wire = frame({'id': 'a', 'status': 'ready'}, [1, 2, 3], '');
      final p = BundleParser();
      expect(p.add(wire.sublist(0, wire.length - 1)), isEmpty);
      expect(p.close, throwsFormatException);
    });
  });

  group('timeouts', () {
    test('one timed-out request is not taken for a lost desktop', () async {
      final d = FakeDesktop([ch(0), ch(1)], ready: {0, 1})..timeouts = 2;
      final errors = <Object>[];
      final b = BookDownloader(
        docId: 'doc1',
        title: 'Book',
        store: store,
        api: () => d,
        poll: const Duration(milliseconds: 20),
        pollMax: const Duration(milliseconds: 160),
        retry: const Duration(milliseconds: 20),
        onTransportError: errors.add,
      )..start();
      await until(() => b.isComplete);
      expect(errors, isEmpty);
      b.dispose();
    });

    test('requests that keep timing out are', () async {
      final d = FakeDesktop([ch(0)], ready: {0})..timeouts = 3;
      final errors = <Object>[];
      final b = BookDownloader(
        docId: 'doc1',
        title: 'Book',
        store: store,
        api: () => d,
        poll: const Duration(milliseconds: 20),
        pollMax: const Duration(milliseconds: 160),
        retry: const Duration(milliseconds: 20),
        onTransportError: errors.add,
      )..start();
      await until(() => b.isComplete);
      expect(errors, hasLength(1));
      expect(errors.single, isA<TimeoutException>());
      b.dispose();
    });
  });

  group('connection dropped mid-download', () {
    test('keeps holding the connection for a while, then lets go', () async {
      var clock = DateTime(2026, 11, 30, 23);
      final chunks = [for (var i = 0; i < 6; i++) ch(i)];
      final d = FakeDesktop(chunks, ready: {0, 1, 2});
      final b = BookDownloader(
        docId: 'doc1',
        title: 'Book',
        store: store,
        api: () => d.down ? null : d,
        poll: const Duration(milliseconds: 20),
        pollMax: const Duration(milliseconds: 160),
        retry: const Duration(milliseconds: 20),
        batch: 3,
        now: () => clock,
      )..start();
      await until(() => b.status == BookDownloadStatus.waiting);
      expect(b.holdsConnection, true);

      // The computer goes away (restart, Wi-Fi blip): still listening
      // for it, so it can come back while the app is in the background.
      d.down = true;
      await until(() => b.status == BookDownloadStatus.offline);
      expect(b.isActive, false);
      expect(b.holdsConnection, true);

      var told = 0;
      b.addListener(() => told++);
      clock = clock.add(BookDownloader.offlineGrace);
      await until(() => told > 0);
      expect(b.holdsConnection, false);

      // Back: it resumes and holds again.
      d.down = false;
      d.ready.addAll({3, 4, 5});
      await until(() => b.isComplete);
      b.dispose();
    });
  });

  group('restored paused download', () {
    test(
      'shows saved progress from disk without calling the desktop',
      () async {
        final chunks = [for (var i = 0; i < 5; i++) ch(i)];
        final d = FakeDesktop(chunks, ready: {0, 1, 2});
        final first = downloader(d)..start();
        await until(() => first.progress.saved == 3);
        first.pause();
        first.dispose();
        d.fetched.clear();
        d.ready.addAll({3, 4});

        final b = downloader(d); // "after an app restart", paused
        await b.restorePaused();
        expect(b.status, BookDownloadStatus.paused);
        expect(b.isActive, false);
        expect(b.progress.saved, 3);
        expect(b.progress.total, 5);
        expect(b.progress.bytes, greaterThan(2000));
        expect(b.doc, isNotNull);
        expect(b.manifest, isNull); // read back when it is resumed
        await Future<void>.delayed(const Duration(milliseconds: 80));
        expect(d.fetched, isEmpty);
        expect(d.synthesizeAllCalls, 1); // only the first run's

        b.resume();
        await until(() => b.isComplete);
        expect(d.fetched, [cid(3), cid(4)]);
        expect(b.progress.saved, 5);
        b.dispose();
      },
    );

    test('a complete book restores as complete, not paused', () async {
      final chunks = [for (var i = 0; i < 3; i++) ch(i)];
      final d = FakeDesktop(chunks, ready: {0, 1, 2});
      final first = downloader(d)..start();
      await until(() => first.isComplete);
      first.dispose();

      final b = downloader(d);
      await b.restorePaused();
      expect(b.isComplete, true);
      expect(b.progress.saved, 3);
      b.dispose();
    });

    test('a complete book restores without listing its part files', () async {
      final chunks = [for (var i = 0; i < 3; i++) ch(i)];
      final d = FakeDesktop(chunks, ready: {0, 1, 2});
      final first = downloader(d)..start();
      await until(() => first.isComplete);
      await first.stop();
      first.dispose();

      final counting = _CountingStore(tmp);
      final b = BookDownloader(
        docId: 'doc1',
        title: 'Book',
        store: counting,
        api: () => d,
      );
      await b.restorePaused();
      expect(b.isComplete, isTrue);
      expect(b.progress.saved, 3);
      expect(b.progress.bytes, greaterThan(3000));
      expect(counting.listings, 0);
      expect(counting.scans, 0);
      b.dispose();
    });
  });

  group('big books: cached size and throttled book.json', () {
    test(
      'restore uses the cached byte total instead of statting files',
      () async {
        final chunks = [for (var i = 0; i < 3; i++) ch(i)];
        final d = FakeDesktop(chunks, ready: {0, 1, 2});
        final first = downloader(d)..start();
        await until(() => first.isComplete);
        first.dispose();
        final bytes = first.progress.bytes;
        await Future<void>.delayed(const Duration(milliseconds: 50));

        final counting = _CountingStore(tmp);
        final b = BookDownloader(
          docId: 'doc1',
          title: 'Book',
          store: counting,
          api: () => d,
        );
        await b.restorePaused();
        expect(counting.scans, 0);
        expect(b.progress.bytes, bytes);
        b.dispose();
      },
    );

    test('a stale or missing cache falls back to the full scan', () async {
      // (Not finished: a finished book trusts its cache, see below.)
      final chunks = [for (var i = 0; i < 4; i++) ch(i)];
      final d = FakeDesktop(chunks, ready: {0, 1, 2});
      final first = downloader(d)..start();
      await until(() => first.progress.saved == 3);
      await first.stop();
      first.dispose();
      final real = first.progress.bytes;

      // A part saved after the cache was last written (app killed).
      await store.saveChunk('doc1', 'extra', opus: Uint8List(10), durationS: 1);
      final counting = _CountingStore(tmp);
      final b = BookDownloader(
        docId: 'doc1',
        title: 'Book',
        store: counting,
        api: () => d,
      );
      await b.restorePaused();
      expect(counting.scans, 1);
      expect(b.progress.bytes, greaterThan(real));
      b.dispose();
    });

    test(
      'book.json is rewritten at most every persistEvery, and on complete',
      () async {
        final chunks = [for (var i = 0; i < 9; i++) ch(i)];
        final d = FakeDesktop(chunks, ready: {for (var i = 0; i < 9; i++) i});
        final counting = _CountingStore(tmp);
        final b = BookDownloader(
          docId: 'doc1',
          title: 'Book',
          store: counting,
          api: () => d,
          poll: const Duration(milliseconds: 20),
          pollMax: const Duration(milliseconds: 160),
          batch: 2,
          persistEvery: const Duration(hours: 1),
        )..start();
        await until(() => b.isComplete);
        await Future<void>.delayed(const Duration(milliseconds: 50));
        // 1 for the first fetch + 1 forced on complete; not one per batch.
        expect(counting.manifestWrites, lessThanOrEqualTo(3));
        final m = await store.manifest('doc1');
        expect(m!.chunks.length, 9);
        b.dispose();
      },
    );

    test('pause writes book.json at once', () async {
      final chunks = [for (var i = 0; i < 6; i++) ch(i)];
      final d = FakeDesktop(chunks, ready: {0, 1, 2, 3, 4, 5})..bundles = true;
      final counting = _CountingStore(tmp);
      late final BookDownloader b;
      var before = -1;
      // Paused mid-transfer, with two parts saved since the last write (the
      // first is not held back; a book that reaches "waiting" writes
      // book.json then anyway).
      d.onBundle = () {
        if (d.bundleCalls == 3) {
          before = counting.manifestWrites;
          b.pause();
        }
      };
      b = BookDownloader(
        docId: 'doc1',
        title: 'Book',
        store: counting,
        api: () => d,
        poll: const Duration(milliseconds: 20),
        pollMax: const Duration(milliseconds: 160),
        batch: 2,
        persistEvery: const Duration(hours: 1),
      )..start();
      await until(() => b.status == BookDownloadStatus.paused);
      expect(b.progress.saved, 4);
      await until(() => counting.manifestWrites > before);
      b.dispose();
    });
  });

  group('a new voice never costs the saved audio', () {
    final chunks = [for (var i = 0; i < 4; i++) ch(i)];
    const all = {0, 1, 2, 3};

    /// The whole book plays from the phone, offline, in [voice] only.
    Future<void> playsOffline(String voice, [ChunkStore? from]) async {
      final src = LocalFirstChunkSource(store: from ?? store, docId: 'doc1');
      final book = await src.open();
      expect(book.chunks.length, chunks.length);
      expect(book.durationsS, everyElement(isNotNull));
      for (var i = 0; i < chunks.length; i++) {
        final audio = await src.chunkAudio(cid(i));
        expect(audio!.first, voiceByte(voice, i), reason: 'part $i');
        expect(await src.words(cid(i)), isNotNull);
      }
    }

    /// A complete book in voice af, whose voice then becomes bf on the
    /// computer, which has [ready] parts of it so far.
    Future<(FakeDesktop, BookDownloader)> changed(
      Set<int> ready, {
      ChunkStore? on,
      Set<int> gaveUp = const {},
    }) async {
      final d = FakeDesktop(chunks, ready: {...all})
        ..bundles = gaveUp.isNotEmpty;
      final b = on == null
          ? downloader(d)
          : BookDownloader(
              docId: 'doc1',
              title: 'Book',
              store: on,
              api: () => d.down ? null : d,
              poll: const Duration(milliseconds: 20),
              retry: const Duration(milliseconds: 20),
              storageRetry: const Duration(milliseconds: 20),
            );
      addTearDown(b.stop);
      b.start();
      await until(() => b.isComplete);
      d
        ..voice = 'bf'
        ..ready.clear()
        ..ready.addAll(ready)
        ..gaveUp.addAll(gaveUp);
      expect(await b.voiceOnComputer('kokoro', 'bf'), isTrue);
      return (d, b);
    }

    test('the old voice plays until the new one is complete', () async {
      final (d, b) = await changed({0, 1});
      final one = b.bytesOnPhone;
      expect(b.hasPlayable, isTrue);
      await until(() => b.status == BookDownloadStatus.waiting);
      expect(b.replacing, isTrue);
      expect(b.progress.saved, 2);
      expect(b.doc!.voiceId, 'af');
      expect((await b.readManifest())!.voiceId, 'af');
      expect(b.bytesOnPhone, greaterThan(one)); // both, for now
      await playsOffline('af');

      d.ready.addAll(all);
      await until(() => b.isComplete);
      expect(b.replacing, isFalse);
      expect(b.doc!.voiceId, 'bf');
      await playsOffline('bf');
      expect(File(store.textChunksPath('doc1')).existsSync(), isTrue);
      // The old voice's space is free again.
      await until(() => Directory('${tmp.path}/chunks').listSync().length == 1);
      expect(b.bytesOnPhone, b.progress.bytes);
    });

    test('connection lost halfway, then an app restart', () async {
      final (d, b) = await changed({0, 1});
      await until(() => b.progress.saved == 2 && b.replacing);
      d.down = true;
      b.connectionChanged();
      await until(() => b.status == BookDownloadStatus.offline);
      await playsOffline('af');
      await b.stop();

      final after = ChunkStore(tmp);
      final again = BookDownloader(
        docId: 'doc1',
        title: 'Book',
        store: after,
        api: () => d.down ? null : d,
        poll: const Duration(milliseconds: 20),
        retry: const Duration(milliseconds: 20),
      );
      addTearDown(again.stop);
      again.start();
      await until(() => again.status == BookDownloadStatus.offline);
      expect(again.replacing, isTrue);
      expect(again.hasPlayable, isTrue);
      expect(again.doc!.voiceId, 'af');
      await playsOffline('af', after);

      d.fetched.clear();
      d
        ..down = false
        ..ready.addAll(all);
      await until(() => again.isComplete);
      expect(d.fetched.toSet(), {cid(2), cid(3)}); // carried on
      await playsOffline('bf', after);
    });

    test('phone full halfway: the old voice stays', () async {
      final fs = FullableStore(tmp);
      final (d, b) = await changed({0}, on: fs);
      await until(() => b.progress.saved == 1 && b.replacing);
      fs.full = true;
      d.ready.addAll(all);
      await until(() => b.status == BookDownloadStatus.storageFull);
      await playsOffline('af', fs);
      fs.full = false;
      await until(() => b.isComplete);
      await playsOffline('bf', fs);
    });

    test('voice changed twice: only a complete one takes over', () async {
      final (d, b) = await changed({0, 1});
      await until(() => b.progress.saved == 2 && b.replacing);
      d
        ..voice = 'cf'
        ..ready.remove(1);
      await until(() => b.progress.saved == 1);
      await playsOffline('af');
      d.ready.addAll(all);
      await until(() => b.isComplete);
      await playsOffline('cf');
    });

    test('voice changed and changed back: nothing is fetched again', () async {
      final (d, b) = await changed({0, 1});
      await until(() => b.progress.saved == 2 && b.replacing);
      d.fetched.clear();
      d
        ..voice = 'af'
        ..ready.addAll(all);
      await until(() => b.isComplete);
      expect(d.fetched, isEmpty);
      expect(b.replacing, isFalse);
      expect(store.hasReplacement('doc1'), isFalse);
      await playsOffline('af');
    });

    test('a partly saved book keeps what it has', () async {
      final d = FakeDesktop(chunks, ready: {0, 1});
      final b = downloader(d)..start();
      addTearDown(b.stop);
      await until(() => b.progress.saved == 2);
      d
        ..voice = 'bf'
        ..ready.clear();
      await until(() => b.replacing);
      final src = LocalFirstChunkSource(store: store, docId: 'doc1');
      await src.open();
      expect((await src.chunkAudio(cid(1)))!.first, voiceByte('af', 1));
      d.ready.addAll(all);
      await until(() => b.isComplete);
      await playsOffline('bf');
    });

    test('a voice with failed parts does not take over', () async {
      final (d, b) = await changed(all, gaveUp: {2});
      await until(() => b.replacementFailed);
      await Future<void>.delayed(const Duration(milliseconds: 100));
      expect(b.isComplete, isFalse);
      await playsOffline('af');
      d.gaveUp.clear();
      await until(() => b.isComplete);
      await playsOffline('bf');
    });

    test('while the player has the book open the swap waits', () async {
      final (d, b) = await changed({0});
      final release = store.hold('doc1');
      d.ready.addAll(all);
      await until(() => b.isComplete);
      expect(b.doc!.voiceId, 'af');
      await playsOffline('af');
      release();
      await until(() => b.doc!.voiceId == 'bf');
      await playsOffline('bf');
    });

    test('closed by an app restart instead: swapped at the start', () async {
      final (d, b) = await changed({0});
      store.hold('doc1');
      d.ready.addAll(all);
      await until(() => b.isComplete);
      await b.stop();
      final after = ChunkStore(tmp);
      final again = BookDownloader(
        docId: 'doc1',
        title: 'Book',
        store: after,
        api: () => null,
      );
      addTearDown(again.stop);
      await again.restorePaused();
      expect(again.isComplete, isTrue);
      expect(again.doc!.voiceId, 'bf');
      await playsOffline('bf', after);
    });

    test(
      'killed in the middle of the swap: finished at the next start',
      () async {
        final (d, b) = await changed({0});
        store.hold('doc1');
        d.ready.addAll(all);
        await until(() => b.isComplete);
        await b.stop();
        final root = '${tmp.path}/chunks/doc1';
        for (final bothMoved in [false, true]) {
          Directory(root).renameSync('$root--old');
          if (bothMoved) Directory('$root--next').renameSync(root);
          final after = ChunkStore(tmp);
          await after.recoverSwap('doc1');
          expect(after.hasReplacement('doc1'), isFalse);
          expect(Directory('$root--old').existsSync(), isFalse);
          expect(File(after.textChunksPath('doc1')).existsSync(), isTrue);
          await playsOffline('bf', after);
          if (!bothMoved) {
            // Set it up again for the other moment.
            Directory('$root--next').createSync();
            for (final f in Directory(root).listSync().whereType<File>()) {
              f.copySync('$root--next/${f.uri.pathSegments.last}');
            }
            File('$root--next/chunks.json').deleteSync();
          }
        }
      },
    );

    test('deleting the book deletes both voices', () async {
      final (_, b) = await changed({0});
      await until(() => b.progress.saved == 1 && b.replacing);
      await b.stop(discard: true);
      await store.deleteBook('doc1');
      expect(Directory('${tmp.path}/chunks').listSync(), isEmpty);
    });

    test('online, a whole saved book still plays from the phone', () async {
      final (_, b) = await changed({0});
      await until(() => b.progress.saved == 1 && b.replacing);
      final remote = _FakeRemote(chunks, {0: 7}, voice: 'kokoro/bf');
      final src = LocalFirstChunkSource(
        store: store,
        docId: 'doc1',
        remote: remote,
      );
      final book = await src.open();
      expect(book.durationsS, everyElement(isNotNull));
      expect((await src.chunkAudio(cid(0)))!.first, voiceByte('af', 0));
      expect(await src.durations(), book.durationsS);
      expect(remote.asked, isEmpty);
    });

    test('a partly saved one plays the parts of the new voice', () async {
      final d = FakeDesktop(chunks, ready: {0, 1});
      final b = downloader(d)..start();
      addTearDown(b.stop);
      await until(() => b.progress.saved == 2);
      d.voice = 'bf';
      await until(() => b.replacing && b.progress.saved == 2);
      final remote = _FakeRemote(chunks, {2: 7}, voice: 'kokoro/bf');
      final src = LocalFirstChunkSource(
        store: store,
        docId: 'doc1',
        remote: remote,
      );
      await src.open();
      expect((await src.chunkAudio(cid(0)))!.first, voiceByte('bf', 0));
      expect((await src.chunkAudio(cid(2)))!.first, 7);
    });
  });

  group('LocalFirstChunkSource', () {
    final chunks = [for (var i = 0; i < 4; i++) ch(i)];

    Future<void> saveSome(Iterable<int> idx) async {
      await store.writeManifest(
        BookManifest(
          docId: 'doc1',
          title: 'Book',
          engineId: 'kokoro',
          voiceId: 'af',
          chunks: chunks,
        ),
      );
      for (final i in idx) {
        await store.saveChunk(
          'doc1',
          cid(i),
          opus: Uint8List.fromList([i, i]),
          durationS: 3.0,
        );
      }
    }

    test('reads saved chunks from disk, falls back to the desktop', () async {
      await saveSome([0, 1]);
      final remote = _FakeRemote(chunks, {2: 5});
      final src = LocalFirstChunkSource(
        store: store,
        docId: 'doc1',
        remote: remote,
      );
      final book = await src.open();
      expect(book.chunks.length, 4);
      expect(book.durationsS, [
        3.0,
        3.0,
        2.0,
        null,
      ]); // saved: own, rest: desktop
      expect(await src.chunkAudio(cid(1)), [1, 1]);
      expect(remote.asked, isEmpty);
      expect(await src.chunkAudio(cid(2)), [5]);
      expect(remote.asked, [cid(2)]);
      expect(await src.chunkAudio(cid(3)), isNull); // desktop: not ready yet
    });

    test('prioritizes only what is not saved', () async {
      await saveSome([0, 1]);
      final remote = _FakeRemote(chunks, {});
      final src = LocalFirstChunkSource(
        store: store,
        docId: 'doc1',
        remote: remote,
      );
      await src.open();
      await src.prioritize([cid(0), cid(1), cid(2)]);
      expect(remote.prioritized, [cid(2)]);
      await src.prioritize([cid(0), cid(1)]);
      expect(remote.prioritized, [cid(2)]); // nothing new to ask for
    });

    test(
      'offline: opens from the saved list, plays saved, stops at the first missing',
      () async {
        await saveSome([0, 1]);
        final src = LocalFirstChunkSource(
          store: store,
          docId: 'doc1',
          remote: _FakeRemote(chunks, {}, offline: true),
        );
        final book = await src.open();
        expect(book.chunks.map((c) => c.id), chunks.map((c) => c.id));
        expect(book.durationsS, [3.0, 3.0, null, null]);
        expect(await src.chunkAudio(cid(0)), [0, 0]);
        expect(await src.chunkAudio(cid(1)), [1, 1]);
        await expectLater(
          src.chunkAudio(cid(2)),
          throwsA(isA<ChunkNotSaved>()),
        );
        await src.prioritize([cid(2)]); // quiet when offline
        expect(await src.durations(), [3.0, 3.0, null, null]);
      },
    );

    test('nextSaved: the next chunk that plays offline, past a gap', () async {
      await saveSome([0, 2]);
      final src = LocalFirstChunkSource(
        store: store,
        docId: 'doc1',
        remote: _FakeRemote(chunks, {}, offline: true),
      );
      await src.open();
      expect(await src.nextSaved(0), 0);
      expect(await src.nextSaved(1), 2);
      expect(await src.nextSaved(3), isNull); // nothing saved after the gap
    });

    test('saved parts in another voice are not played', () async {
      await saveSome([0, 1]);
      final remote = _FakeRemote(chunks, {
        0: 7,
        1: 7,
        2: 7,
      }, voice: 'kokoro/bf');
      final src = LocalFirstChunkSource(
        store: store,
        docId: 'doc1',
        remote: remote,
      );
      final book = await src.open();
      expect(book.durationsS, [2.0, 2.0, 2.0, null]); // the desktop's only
      expect(await src.chunkAudio(cid(0)), [7]);
      await src.prioritize([cid(0)]);
      expect(remote.prioritized, [cid(0)]);
    });

    // The computer read the book again: the same ids, other text.
    List<StreamChunk> readAgain() => [
      chunks.first,
      for (var i = 1; i < 4; i++)
        StreamChunk(id: cid(i), index: i, sentenceIds: ['n$i'], textLength: 77),
    ];

    test('a whole saved book plays its own version, not a mix, once its text '
        'changed on the computer', () async {
      await saveSome([0, 1, 2, 3]);
      final remote = _FakeRemote(readAgain(), {0: 7, 1: 7, 2: 7, 3: 7});
      final src = LocalFirstChunkSource(
        store: store,
        docId: 'doc1',
        remote: remote,
      );
      final book = await src.open();
      expect(book.chunks.map((c) => c.textLength), [
        for (final c in chunks) c.textLength,
      ]);
      expect(await src.chunkAudio(cid(1)), [1, 1]);
      expect(remote.asked, isEmpty);
    });

    test('a partly saved book: parts whose text changed come from the '
        'computer', () async {
      await saveSome([0, 1]);
      final remote = _FakeRemote(readAgain(), {0: 7, 1: 7, 2: 7});
      final src = LocalFirstChunkSource(
        store: store,
        docId: 'doc1',
        remote: remote,
      );
      final book = await src.open();
      expect(book.durationsS, [2.0, 2.0, 2.0, null]);
      expect(await src.chunkAudio(cid(0)), [0, 0]); // unchanged: from here
      expect(await src.chunkAudio(cid(1)), [7]);
      expect(await src.nextSaved(1), isNull);
      await src.prioritize([cid(0), cid(1)]);
      expect(remote.prioritized, [cid(1)]);
    });

    test('without any desktop (no pairing) it behaves the same', () async {
      await saveSome([0]);
      final src = LocalFirstChunkSource(store: store, docId: 'doc1');
      await src.open();
      expect(await src.chunkAudio(cid(0)), [0, 0]);
      await expectLater(src.chunkAudio(cid(1)), throwsA(isA<ChunkNotSaved>()));
    });

    test('the missing-part message says what to do', () {
      expect(streamStatusMessage(StreamStatus.notSaved), notSavedMessage);
      expect(notSavedMessage, contains("isn't on this phone yet"));
      expect(notSavedMessage, contains('back near your computer'));
    });
  });
}

class _FakeRemote implements ChunkSource, VoicedSource {
  _FakeRemote(
    this.chunks,
    this.audio, {
    this.offline = false,
    this.voice = 'kokoro/af',
  });
  @override
  final String? voice;
  final List<StreamChunk> chunks;
  final Map<int, int> audio; // chunk index -> byte value (ready on the desktop)
  final bool offline;
  final asked = <String>[];
  final prioritized = <String>[];

  void _check() {
    if (offline) throw StreamOffline('offline');
  }

  @override
  Future<StreamBook> open() async {
    _check();
    return StreamBook.playable(chunks, [
      for (var i = 0; i < chunks.length; i++) audio.containsKey(i) ? 2.0 : null,
    ]);
  }

  @override
  Future<List<double?>> durations() async {
    _check();
    return [
      for (var i = 0; i < chunks.length; i++) audio.containsKey(i) ? 2.0 : null,
    ];
  }

  @override
  Future<BookText?> bookText() async => null;

  @override
  Future<Uint8List?> chunkAudio(String chunkId) async {
    _check();
    asked.add(chunkId);
    final i = chunks.indexWhere((c) => c.id == chunkId);
    final v = audio[i];
    return v == null ? null : Uint8List.fromList([v]);
  }

  int released = 0;
  @override
  Future<void> release() async => released++;

  @override
  Future<void> prioritize(List<String> chunkIds) async {
    _check();
    prioritized.addAll(chunkIds);
  }
}
