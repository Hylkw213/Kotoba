import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/player/logic/sleep_timer.dart';
import 'package:kotoba_companion/player/logic/sync_decision.dart';
import 'package:kotoba_companion/player/logic/timeline_map.dart';
import 'package:kotoba_companion/protocol/models.dart';

Timeline sampleTimeline() => const Timeline(
  exportId: 'e',
  docId: 'd',
  durationMs: 30000,
  chapters: [
    TimelineChapter('One', 0, 10000),
    TimelineChapter('Two', 10000, 20000),
    TimelineChapter('Three', 20000, 30000),
  ],
  segments: [
    TimelineSegment('c1', 's1', 0, 4000),
    TimelineSegment('c2', 's2', 5000, 9000), // gap 4000..5000
    TimelineSegment('c3', 's3', 12000, 18000), // gap 9000..12000
  ],
);

void main() {
  group('msForSentenceOrNext', () {
    final m = TimelineMap(
      const Timeline(
        exportId: 'e',
        docId: 'd',
        durationMs: 30000,
        chapters: [],
        segments: [
          TimelineSegment(
            'c1',
            'b2:s1',
            1000,
            4000,
            sentenceIds: ['b2:s1', 'b2:s2'],
          ),
          TimelineSegment('c2', 'b10:s1', 5000, 9000),
        ],
      ),
    );
    test('exact sentence maps with offset', () {
      expect(m.msForSentenceOrNext('b2:s2', 1.5), 2500);
    });
    test('unknown sentence goes to the next following segment', () {
      expect(m.msForSentenceOrNext('b1:s7', 0), 1000);
      expect(m.msForSentenceOrNext('b3:s1', 0), 5000);
      expect(m.msForSentenceOrNext('b9:s20', 0), 5000); // numeric, not lexical
    });
    test('past everything: the last one; unparseable: null', () {
      // Skipped notes at the very end: the last part, not the beginning.
      expect(m.msForSentenceOrNext('b99:s1', 0), 5000);
      expect(m.msForSentenceOrNext('weird', 0), isNull);
    });
  });

  group('TimelineMap', () {
    final m = TimelineMap(sampleTimeline());

    test('inside a segment gives the offset', () {
      final h = m.locate(6500)!;
      expect(h.segment.sentenceId, 's2');
      expect(h.offsetMs, 1500);
    });

    test('segment boundaries', () {
      expect(m.locate(0)!.segment.sentenceId, 's1');
      expect(m.locate(5000)!.offsetMs, 0);
      expect(m.locate(5000)!.segment.sentenceId, 's2');
    });

    test('a gap belongs to the NEXT segment with offset 0', () {
      final h = m.locate(4500)!;
      expect(h.segment.sentenceId, 's2');
      expect(h.offsetMs, 0);
      final h2 = m.locate(9000)!; // end is exclusive: in the gap
      expect(h2.segment.sentenceId, 's3');
      expect(h2.offsetMs, 0);
    });

    test('before first / after last', () {
      final early = TimelineMap(
        const Timeline(
          exportId: '',
          docId: '',
          durationMs: 10,
          chapters: [],
          segments: [TimelineSegment('c', 's', 500, 1000)],
        ),
      );
      expect(early.locate(100)!.segment.sentenceId, 's');
      expect(early.locate(100)!.offsetMs, 0);
      expect(m.locate(25000)!.segment.sentenceId, 's3');
    });

    test('no segments', () {
      final e = TimelineMap(
        const Timeline(
          exportId: '',
          docId: '',
          durationMs: 0,
          chapters: [],
          segments: [],
        ),
      );
      expect(e.locate(10), isNull);
      expect(e.hasChapters, isFalse);
      expect(e.chapterIndexAt(10), -1);
    });

    test('msForSentence maps back and clamps', () {
      expect(m.msForSentence('s2', 1.5), 6500);
      expect(m.msForSentence('s2', 99), 9000);
      expect(m.msForSentence('nope', 0), isNull);
    });

    test('chapter lookup', () {
      expect(m.chapterIndexAt(0), 0);
      expect(m.chapterIndexAt(9999), 0);
      expect(m.chapterIndexAt(10000), 1);
      expect(m.chapterIndexAt(999999), 2);
      expect(m.chapterTitleAt(15000), 'Two');
      expect(m.nextChapterStartMs(15000), 20000);
      expect(m.nextChapterStartMs(25000), isNull);
      expect(m.chapterEndMsAt(15000), 20000);
    });

    test('previous chapter restarts, then goes back', () {
      expect(m.previousChapterStartMs(15000), 10000); // >3s in: restart
      expect(m.previousChapterStartMs(11000), 0); // near start: previous
      expect(m.previousChapterStartMs(500), 0);
    });

    test('formatHms', () {
      expect(formatHms(0), '0:00');
      expect(formatHms(65000), '1:05');
      expect(formatHms(3661000), '1:01:01');
      expect(formatHms(-5), '0:00');
    });
  });

  group('SleepTimerState', () {
    final t0 = DateTime(2026, 1, 1, 12);

    test('off does nothing', () {
      final t = const SleepTimerState.off().tick(now: t0, positionMs: 0);
      expect(t.expired, isFalse);
      expect(t.remaining, isNull);
      expect(t.volume, 1.0);
    });

    test('duration counts down, fades over the last 10 s, then expires', () {
      final s = SleepTimerState.after(const Duration(minutes: 15), t0);
      var t = s.tick(now: t0.add(const Duration(minutes: 5)), positionMs: 0);
      expect(t.remaining, const Duration(minutes: 10));
      expect(t.volume, 1.0);
      t = s.tick(
        now: t0.add(const Duration(minutes: 14, seconds: 55)),
        positionMs: 0,
      );
      expect(t.volume, closeTo(0.5, 1e-9));
      expect(t.expired, isFalse);
      t = s.tick(now: t0.add(const Duration(minutes: 15)), positionMs: 0);
      expect(t.expired, isTrue);
      expect(t.volume, 0);
    });

    test('end of chapter scales by speed', () {
      const s = SleepTimerState.endOfChapter(100000);
      var t = s.tick(now: t0, positionMs: 40000, speed: 2.0);
      expect(t.remaining, const Duration(seconds: 30));
      t = s.tick(now: t0, positionMs: 99900);
      expect(t.expired, isTrue);
      expect(t.volume, 0);
    });
  });

  group('sync decision', () {
    final localAt = DateTime.utc(2026, 1, 1, 10);
    test('newer desktop + far apart -> offer', () {
      expect(
        shouldOfferDesktopResume(
          desktopActiveAt: localAt.add(const Duration(hours: 1)),
          localUpdatedAt: localAt,
          desktopMs: 400000,
          localMs: 100000,
        ),
        isTrue,
      );
    });
    test('older desktop -> no offer', () {
      expect(
        shouldOfferDesktopResume(
          desktopActiveAt: localAt.subtract(const Duration(minutes: 1)),
          localUpdatedAt: localAt,
          desktopMs: 400000,
          localMs: 100000,
        ),
        isFalse,
      );
    });
    test('within 30 s -> no offer', () {
      expect(
        shouldOfferDesktopResume(
          desktopActiveAt: localAt.add(const Duration(hours: 1)),
          localUpdatedAt: localAt,
          desktopMs: 120000,
          localMs: 100000,
        ),
        isFalse,
      );
    });
    test('never played locally counts as older', () {
      expect(
        shouldOfferDesktopResume(
          desktopActiveAt: localAt,
          localUpdatedAt: null,
          desktopMs: 500000,
          localMs: 0,
        ),
        isTrue,
      );
    });
    test('missing desktop data -> no offer', () {
      expect(
        shouldOfferDesktopResume(
          desktopActiveAt: null,
          localUpdatedAt: null,
          desktopMs: 5,
          localMs: 999999,
        ),
        isFalse,
      );
    });
    test('parseDesktopTime treats zone-less as UTC', () {
      expect(
        parseDesktopTime('2026-01-01T10:00:00'),
        DateTime.utc(2026, 1, 1, 10),
      );
      expect(
        parseDesktopTime('2026-01-01T12:00:00+02:00'),
        DateTime.utc(2026, 1, 1, 10),
      );
      expect(parseDesktopTime(null), isNull);
    });
    test('PendingPosition json round trip', () {
      const p = PendingPosition(
        docId: 'd',
        sentenceId: 's',
        offsetS: 1.5,
        atMs: 7,
      );
      final q = PendingPosition.fromJson(p.toJson());
      expect([q.docId, q.sentenceId, q.offsetS, q.atMs], ['d', 's', 1.5, 7]);
    });
  });
}
