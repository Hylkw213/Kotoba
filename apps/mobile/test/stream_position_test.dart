import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/player/logic/stream_plan.dart';
import 'package:kotoba_companion/player/logic/timeline_map.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:shared_preferences/shared_preferences.dart';

StreamChunk _ch(int i) =>
    StreamChunk(id: 'c$i', index: i, sentenceIds: ['s$i'], textLength: 100);

TimelineMap _map(List<double?> durations) {
  final chunks = [for (var i = 0; i < durations.length; i++) _ch(i)];
  return TimelineMap(StreamTimeline(chunks, durations).toTimeline('d'));
}

void main() {
  test('a streamed position is kept as a place in the text, so it survives '
      'estimates turning into real durations', () async {
    SharedPreferences.setMockInitialValues({});
    final store = PlayerStore(await SharedPreferences.getInstance());
    // Saved while chunk 0 and 1 were still estimated.
    final estimated = _map([null, null, 3.0]);
    final hit = estimated.locate(estimated.msForSentence('s2', 1.5)!)!;
    final ms = hit.segment.startMs + 1500;
    await store.savePosition(
      'stream-d',
      ms,
      DateTime(2026),
      sentenceId: hit.segment.sentenceId,
      offsetS: 1.5,
    );
    // Reopened once the real durations are known.
    final real = _map([60.0, 90.0, 3.0]);
    final saved = store.position('stream-d')!;
    expect(saved.sentenceId, 's2');
    expect(saved.msOn(real), 150000 + 1500);
    expect(saved.msOn(null), ms); // no map: the plain number
  });

  test('an older saved position (milliseconds only) still restores', () async {
    SharedPreferences.setMockInitialValues({});
    final store = PlayerStore(await SharedPreferences.getInstance());
    await store.savePosition('e1', 7000, DateTime(2026));
    final saved = store.position('e1')!;
    expect(saved.sentenceId, isNull);
    expect(saved.msOn(_map([10.0])), 7000);
  });
}
