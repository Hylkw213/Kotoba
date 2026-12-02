import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/player/left_off_text.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/storage/chunk_store.dart';

BookManifest book(String id, {int parts = 3}) => BookManifest(
  docId: id,
  title: 'Book',
  engineId: 'kokoro',
  voiceId: 'af',
  chunks: [
    for (var i = 0; i < parts; i++)
      StreamChunk(id: 'c$i', index: i, sentenceIds: ['s$i'], textLength: 10),
  ],
  durations: {for (var i = 0; i < parts; i++) 'c$i': 2.0},
);

void main() {
  test(
    'a downloading book: built from its list, again when it changes',
    () async {
      final m = book('live');
      final a = await partsMapFor('live', m, null);
      expect(a!.timeline.durationMs, 6000);
      expect(await partsMapFor('live', m, null), same(a));
      m.durations['c0'] = 3.0;
      final b = await partsMapFor('live', m, null);
      expect(b, isNot(same(a)));
      expect(b!.timeline.durationMs, 7000);
    },
  );

  test('a complete book: read from disk once, a few books kept', () async {
    var reads = 0;
    Future<BookManifest?> Function() reader(String id) => () async {
      reads++;
      return book(id);
    };
    final first = await partsMapFor('done0', null, reader('done0'));
    expect(first!.timeline.durationMs, 6000);
    await partsMapFor('done0', null, reader('done0'));
    expect(reads, 1);

    // More books than are kept push the first one out.
    for (var i = 1; i <= keptTimelineMaps; i++) {
      await partsMapFor('done$i', null, reader('done$i'));
    }
    expect(reads, 1 + keptTimelineMaps);
    await partsMapFor('done0', null, reader('done0'));
    expect(reads, 2 + keptTimelineMaps);
  });

  test('nothing saved yet is not remembered', () async {
    BookManifest? saved;
    var reads = 0;
    Future<BookManifest?> read() async {
      reads++;
      return saved;
    }

    expect(await partsMapFor('later', null, read), isNull);
    saved = book('later');
    expect(await partsMapFor('later', null, read), isNotNull);
    expect(reads, 2);
    expect(await partsMapFor('none', null, null), isNull);
  });
}
