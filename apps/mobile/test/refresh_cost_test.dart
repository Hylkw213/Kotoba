import 'dart:io';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/protocol/stream_source.dart';
import 'package:kotoba_companion/storage/chunk_store.dart';

class _CountingStore extends ChunkStore {
  _CountingStore(super.baseDir);
  int hasOpusCalls = 0, metaReads = 0, listings = 0;

  @override
  bool hasOpus(String docId, String chunkId) {
    hasOpusCalls++;
    return super.hasOpus(docId, chunkId);
  }

  @override
  Future<SavedChunkMeta?> readMeta(String docId, String chunkId) {
    metaReads++;
    return super.readMeta(docId, chunkId);
  }

  @override
  Future<Set<String>> savedIds(String docId) {
    listings++;
    return super.savedIds(docId);
  }
}

void main() {
  late Directory tmp;
  late _CountingStore store;
  final chunks = [
    for (var i = 0; i < 50; i++)
      StreamChunk(id: 'c$i', index: i, sentenceIds: ['s$i'], textLength: 100),
  ];
  setUp(() {
    tmp = Directory.systemTemp.createTempSync('kotoba_refresh');
    store = _CountingStore(tmp);
  });
  tearDown(() => tmp.deleteSync(recursive: true));

  test('durations() does no per-chunk file IO after the first load', () async {
    await store.writeManifest(
      BookManifest(
        docId: 'd',
        title: 'B',
        engineId: 'k',
        voiceId: 'v',
        chunks: chunks,
      ),
    );
    for (var i = 0; i < 10; i++) {
      await store.saveChunk(
        'd',
        'c$i',
        opus: Uint8List.fromList([1]),
        durationS: 2.0,
      );
    }
    final src = LocalFirstChunkSource(store: store, docId: 'd');
    await src.open();
    final listed = store.listings;
    store.hasOpusCalls = store.metaReads = 0;
    for (var k = 0; k < 3; k++) {
      final d = await src.durations();
      expect(d.take(10), everyElement(2.0));
      expect(d.skip(10), everyElement(isNull));
    }
    expect(store.hasOpusCalls, 0);
    expect(store.metaReads, 0);
    expect(store.listings, listed);
  });

  test('parts saved later get durations without re-reading meta', () async {
    await store.writeManifest(
      BookManifest(
        docId: 'd',
        title: 'B',
        engineId: 'k',
        voiceId: 'v',
        chunks: chunks,
      ),
    );
    final src = LocalFirstChunkSource(store: store, docId: 'd');
    await src.open();
    for (var i = 0; i < 5; i++) {
      await store.saveChunk(
        'd',
        'c$i',
        opus: Uint8List.fromList([1]),
        durationS: 4.0,
      );
    }
    store.metaReads = 0;
    expect((await src.durations()).take(5), everyElement(4.0));
    expect(store.metaReads, 0);
  });

  test('a saved part with unknown duration is read once only', () async {
    await store.writeManifest(
      BookManifest(
        docId: 'd',
        title: 'B',
        engineId: 'k',
        voiceId: 'v',
        chunks: chunks,
      ),
    );
    await store.saveChunk(
      'd',
      'c0',
      opus: Uint8List.fromList([1]),
      durationS: null,
    );
    final fresh = _CountingStore(tmp); // as after an app restart
    final src = LocalFirstChunkSource(store: fresh, docId: 'd');
    await src.open();
    await src.durations();
    await src.durations();
    expect(fresh.metaReads, 1);
  });
}
