import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/player/logic/left_off.dart';
import 'package:kotoba_companion/player/logic/stream_plan.dart';
import 'package:kotoba_companion/protocol/models.dart';

void main() {
  final chunks = [
    for (var i = 0; i < 10; i++)
      StreamChunk(id: 'c$i', index: i, sentenceIds: ['s$i'], textLength: 100),
  ];
  final durations = List<double?>.filled(10, 100.0); // 10 x 100 s
  final map = streamMapFor(chunks, durations);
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

  test('label equals streamStartMs for streamed books', () {
    final cases = <(DocSummary?, int?, DateTime?)>[
      (null, 1769000, saved),
      (doc(), 1769000, saved),
      (doc(sentence: 's5', active: '2026-01-01T13:00:00Z'), 1769000, saved),
      (doc(sentence: 's5', active: '2026-01-01T11:00:00Z'), 1769000, saved),
      (doc(sentence: 's5'), null, null),
    ];
    for (final (d, ms, at) in cases) {
      final start = streamStartMs(map, d, localMs: ms, localUpdatedAt: at);
      expect(
        restingPositionMs(
          isStream: true,
          map: map,
          doc: d,
          localMs: ms,
          localUpdatedAt: at,
        ),
        start > 0 ? start : null,
      );
    }
  });

  test('desktop newer than the phone: shows the desktop position', () {
    final ms = restingPositionMs(
      isStream: true,
      map: map,
      doc: doc(sentence: 's5', active: '2026-01-01T13:00:00Z'),
      localMs: 900000,
      localUpdatedAt: saved,
    );
    expect(ms, 500000);
  });

  test('phone newer, or no desktop info: shows the phone position', () {
    expect(
      restingPositionMs(
        isStream: true,
        map: map,
        doc: doc(sentence: 's5', active: '2026-01-01T11:00:00Z'),
        localMs: 900000,
        localUpdatedAt: saved,
      ),
      900000,
    );
    expect(
      restingPositionMs(
        isStream: false,
        map: map,
        doc: null,
        localMs: 900000,
        localUpdatedAt: saved,
      ),
      900000,
    );
    expect(
      restingPositionMs(
        isStream: false,
        map: map,
        doc: null,
        localMs: null,
        localUpdatedAt: null,
      ),
      isNull,
    );
  });

  test('downloaded file: same decision as desktopStartMs', () {
    final d = doc(sentence: 's5', active: '2026-01-01T13:00:00Z');
    expect(
      restingPositionMs(
        isStream: false,
        map: map,
        doc: d,
        localMs: 900000,
        localUpdatedAt: saved,
      ),
      desktopStartMs(map: map, doc: d, localMs: 900000, localUpdatedAt: saved),
    );
    // A local position at the very end restarts, like the controller.
    expect(
      restingPositionMs(
        isStream: false,
        map: map,
        doc: doc(),
        localMs: map.timeline.durationMs,
        localUpdatedAt: saved,
      ),
      isNull,
    );
  });
}
