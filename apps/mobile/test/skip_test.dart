import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/player/logic/read_along.dart';
import 'package:kotoba_companion/player/logic/stream_plan.dart';
import 'package:kotoba_companion/player/logic/timeline_map.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/protocol/stream_source.dart';
import 'package:kotoba_companion/protocol/text_models.dart';

// The first 30 chunks of "The Way of Kings" as `GET /api/docs/{id}/chunks`
// returns them (`skipped` is the desktop's rule: front matter is skipped by
// default; chunks 1-11 and 13 are the "TOR BOOKS BY ..." list and similar).
List<Map<String, dynamic>> _raw() =>
    (jsonDecode(
              File('test/fixtures/way_of_kings_chunks.json').readAsStringSync(),
            )
            as List)
        .cast<Map<String, dynamic>>();

void main() {
  final raw = _raw();
  final skippedIdx = {
    for (final c in raw)
      if (c['skipped'] == true) c['index'] as int,
  };
  final all = [for (final c in raw) StreamChunk.fromJson(c)];

  test('fixture has skipped front matter in the middle of the start', () {
    expect(skippedIdx, containsAll([1, 2, 11, 13]));
    expect(skippedIdx, isNot(contains(0)));
    expect(skippedIdx, isNot(contains(14)));
  });

  test('StreamBook.playable drops skipped chunks and their durations', () {
    final durs = <double?>[for (var i = 0; i < all.length; i++) i.toDouble()];
    final b = StreamBook.playable(all, durs);
    expect(b.chunks.length, all.length - skippedIdx.length);
    expect(b.chunks.any((c) => c.skipped), isFalse);
    expect(b.durationsS.length, b.chunks.length);
    // Durations stay aligned with their chunks.
    for (var i = 0; i < b.chunks.length; i++) {
      expect(b.durationsS[i], b.chunks[i].index.toDouble());
    }
  });

  test('timeline excludes skipped chunks from duration', () {
    final b = StreamBook.playable(all, List<double?>.filled(all.length, 2.0));
    final tl = StreamTimeline(b.chunks, b.durationsS);
    expect(tl.totalMs, b.chunks.length * 2000);
  });

  test(
    'start: no position -> first playable, skipped part -> what follows',
    () {
      final b = StreamBook.playable(all, List<double?>.filled(all.length, 1.0));
      final tl = StreamTimeline(b.chunks, b.durationsS).toTimeline('d');
      final map = TimelineMap(tl);
      DocSummary doc(String? sid) => DocSummary(
        id: 'd',
        title: 't',
        filename: 'f',
        format: 'epub',
        status: 'ready',
        hasCover: false,
        positionSentenceId: sid,
      );
      expect(streamStartMs(map, doc(null)), 0);
      final skippedSid = (raw[3]['sentence_ids'] as List).first as String;
      // The first part (1 s) comes before it: on with the one after it.
      expect(streamStartMs(map, doc(skippedSid)), 1000);
      // A real position in content that follows is still honored.
      final later = (raw[14]['sentence_ids'] as List).first as String;
      expect(
        streamStartMs(map, doc(later)),
        b.chunks.indexWhere((c) => c.index == 14) * 1000,
      );
    },
  );

  test('a place in a part that is skipped now: on with what follows it', () {
    // Ten parts of 10 s; the fifth, a footnote, is left out.
    final chunks = [
      for (var i = 0; i < 10; i++)
        if (i != 4)
          StreamChunk(
            id: 'c$i',
            index: i,
            sentenceIds: ['b$i:s0'],
            textLength: 100,
          ),
    ];
    final map = TimelineMap(
      StreamTimeline(chunks, List.filled(9, 10.0)).toTimeline('d'),
    );
    final doc = DocSummary(
      id: 'd',
      title: 't',
      filename: 'f',
      format: 'epub',
      status: 'ready',
      hasCover: false,
      positionSentenceId: 'b4:s0',
      positionOffsetS: 3,
    );
    expect(streamStartMs(map, doc), 40000);
    // The phone's own place too: the times saved then mean another one now.
    final saved = SavedPosition(
      43000 + 60000,
      DateTime.utc(2026),
      sentenceId: 'b4:s0',
      offsetS: 3,
    );
    expect(saved.msOn(map), 40000);
  });

  test('stream start: local position vs desktop (newer wins)', () {
    final b = StreamBook.playable(all, List<double?>.filled(all.length, 1.0));
    final map = TimelineMap(
      StreamTimeline(b.chunks, b.durationsS).toTimeline('d'),
    );
    final sid = (raw[14]['sentence_ids'] as List).first as String;
    DocSummary doc({String? sentence, String? active}) => DocSummary(
      id: 'd',
      title: 't',
      filename: '',
      format: '',
      status: 'ready',
      hasCover: false,
      positionSentenceId: sentence,
      lastActiveAt: active,
    );
    final saved = DateTime.utc(2026, 1, 1, 12);
    // Offline / manifest doc without a position: the local one is used.
    expect(
      streamStartMs(map, doc(), localMs: 1234000, localUpdatedAt: saved),
      1234000,
    );
    expect(streamStartMs(map, null, localMs: 5000), 5000);
    final desk = streamStartMs(map, doc(sentence: sid));
    expect(desk, greaterThan(0));
    // Local saved after the desktop was last active: local wins.
    expect(
      streamStartMs(
        map,
        doc(sentence: sid, active: '2026-01-01T11:00:00Z'),
        localMs: 777,
        localUpdatedAt: saved,
      ),
      777,
    );
    // Desktop active after the local save: desktop wins.
    expect(
      streamStartMs(
        map,
        doc(sentence: sid, active: '2026-01-01T13:00:00Z'),
        localMs: 777,
        localUpdatedAt: saved,
      ),
      desk,
    );
  });

  test('older desktop (no skipped field) skips nothing', () {
    final c = StreamChunk.fromJson({
      'id': 'x',
      'index': 0,
      'sentence_ids': ['b0:s0'],
      'text': 'hi',
    });
    expect(c.skipped, isFalse);
  });

  group('read-along text', () {
    final chunks = [for (final c in raw) TextChunk.fromJson(c)];

    test('skipped chunks are not shown', () {
      final idx = ReadAlongIndex(chunks);
      expect(idx.entries.length, chunks.length - skippedIdx.length);
      expect(idx.entryOf(raw[3]['id'] as String), isNull);
      expect(idx.entryOf(raw[14]['id'] as String), isNotNull);
    });

    test('an export timeline (onlyIds) decides alone', () {
      final ids = {for (final c in chunks) c.id};
      expect(
        ReadAlongIndex(chunks, onlyIds: ids).entries.length,
        chunks.length,
      );
    });

    test('flag survives the offline copy', () {
      final again = TextChunk.fromJson(chunks[3].toJson());
      expect(again.skipped, isTrue);
    });
  });
}
