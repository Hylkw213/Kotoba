import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/logic/history.dart';
import 'package:kotoba_companion/player/logic/left_off.dart';
import 'package:kotoba_companion/player/logic/timeline_map.dart';
import 'package:kotoba_companion/protocol/friendly_error.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/widgets/confirm_stop.dart';

void main() {
  exportTextTests();
  test('export delivery fields follow the api shape', () {
    final d = ExportItem.fromJson({
      'job_id': 'j',
      'status': 'done',
      'progress': 100,
      'delivered_at': '2026-11-01T10:00:00Z',
      'file_present': false,
    });
    expect(d.isDelivered, isTrue);
    expect(d.removedFromComputer, isTrue);
    final old = ExportItem.fromJson({
      'job_id': 'j',
      'status': 'done',
      'progress': 100,
    });
    expect(old.isDelivered, isFalse);
    expect(old.removedFromComputer, isFalse);
  });
  group('job progress scale (api is 0-100)', () {
    test('1.4 is 1%, not 140%', () {
      final e = ExportItem.fromJson({
        'job_id': 'j',
        'status': 'running',
        'progress': 1.4,
      });
      expect(e.fraction, closeTo(0.014, 1e-9));
      expect(percentLabel(e.fraction), '1%');
      expect(
        exportProgressText(fraction: e.fraction, stage: 'synthesizing'),
        'Generating audio (1%)',
      );
    });
    test('0.9 is 0%, 99.6 is not done yet, 100 is 100%, overflow clamps', () {
      expect(percentLabel(progressToFraction(0.9)), '0%');
      expect(percentLabel(progressToFraction(99.6)), '99%');
      expect(percentLabel(0.29), '29%');
      expect(percentLabel(progressToFraction(100.0)), '100%');
      expect(progressToFraction(250), 1.0);
      expect(progressToFraction(-3), 0.0);
      expect(progressToFraction(null), 0.0);
    });
    test('JobInfo and message', () {
      final j = JobInfo.fromJson({
        'id': 'j',
        'status': 'running',
        'progress': 42.0,
      });
      expect(j.fraction, closeTo(0.42, 1e-9));
      expect(
        exportProgressText(fraction: j.fraction, message: 'Encoding MP3'),
        'Encoding MP3 (42%)',
      );
    });
    test('stage parsed from progress_snapshot', () {
      final e = ExportItem.fromJson({
        'job_id': 'j',
        'status': 'running',
        'progress': 90,
        'progress_snapshot': {'stage': 'encoding'},
      });
      expect(e.stage, 'encoding');
    });
  });

  group('friendly export errors', () {
    test('engine unreachable', () {
      final f = friendlyExportError(
        "could not reach engine 'kokoro' (kokoro) to load it: [Errno -3] Temporary failure in name resolution",
      );
      expect(
        f.summary,
        startsWith("The voice engine isn't running on your computer"),
      );
      expect(f.details, contains('Errno -3'));
    });
    test('generic fallback keeps details', () {
      final f = friendlyExportError('boom');
      expect(
        f.summary,
        'The audiobook could not be prepared on your computer.',
      );
      expect(f.details, 'boom');
      expect(friendlyExportError(null).details, isNull);
    });
  });

  group('left-off logic', () {
    const tl = Timeline(
      exportId: 'e',
      docId: 'd',
      durationMs: 60000,
      chapters: [
        TimelineChapter('Intro', 0, 30000),
        TimelineChapter('Late', 30000, 60000),
      ],
      segments: [
        TimelineSegment('c1', 's1', 0, 4000),
        TimelineSegment('c9', 's9', 40000, 50000, sentenceIds: ['s9', 's10']),
      ],
    );
    final map = TimelineMap(tl);
    DocSummary doc(String sid, {String? at}) => DocSummary(
      id: 'd',
      title: 't',
      filename: 'f',
      format: 'epub',
      status: 'ready',
      hasCover: false,
      positionSentenceId: sid,
      positionOffsetS: 1,
      lastActiveAt: at,
    );

    test('subtitle', () {
      expect(leftOffSubtitle(null, map), 'Not started');
      expect(leftOffSubtitle(0, map), 'Not started');
      expect(leftOffSubtitle(3723000, null), 'Left off at 1:02:03');
      expect(leftOffSubtitle(41000, map), 'Left off at Late · 0:41');
    });
    test('position choice: far apart only, newer flag, where it opened', () {
      final c = positionChoice(
        map: map,
        doc: doc('s10', at: '2030-01-01T00:00:00Z'),
        phoneMs: 2000,
        phoneUpdatedAt: DateTime(2026),
        startedMs: 41000,
      )!;
      expect(c.desktopMs, 41000);
      expect(c.desktopChapter, 'Late');
      expect(c.phoneChapter, 'Intro');
      expect(c.desktopNewer, isTrue);
      expect(c.atDesktop, isTrue);
      final older = positionChoice(
        map: map,
        doc: doc('s10', at: '2001-01-01T00:00:00Z'),
        phoneMs: 2000,
        phoneUpdatedAt: DateTime(2026),
        startedMs: 2000,
      )!;
      expect(older.desktopNewer, isFalse);
      expect(older.atDesktop, isFalse);
      // Within 30 s, no phone position, or an unknown sentence: no question.
      for (final (sid, phone) in [('s10', 20000), ('s10', 0), ('nope', 2000)]) {
        expect(
          positionChoice(
            map: map,
            doc: doc(sid),
            phoneMs: phone,
            phoneUpdatedAt: DateTime(2026),
            startedMs: 0,
          ),
          isNull,
        );
      }
    });

    test('desktop point via sentence_ids, newer flag, threshold', () {
      final p = desktopPoint(
        map: map,
        doc: doc('s10', at: '2030-01-01T00:00:00Z'),
        localMs: 0,
        localUpdatedAt: DateTime(2026),
      );
      expect(p!.ms, 41000);
      expect(p.chapterTitle, 'Late');
      expect(p.newer, isTrue);
      final old = desktopPoint(
        map: map,
        doc: doc('s10', at: '2001-01-01T00:00:00Z'),
        localMs: 0,
        localUpdatedAt: DateTime(2026),
      );
      expect(old!.newer, isFalse);
      expect(
        desktopPoint(
          map: map,
          doc: doc('s10'),
          localMs: 40000,
          localUpdatedAt: null,
        ),
        isNull,
      );
      expect(
        desktopPoint(
          map: map,
          doc: doc('nope'),
          localMs: 0,
          localUpdatedAt: null,
        ),
        isNull,
      );
    });
  });
}

void exportTextTests() {
  group('export wording', () {
    test('one finished rule: marked finished or read to the end', () {
      DocSummary d(double? p, {bool fin = false}) => DocSummary(
        id: 'a',
        title: 't',
        filename: 'f',
        format: 'epub',
        status: 'ready',
        hasCover: false,
        readingProgress: p,
        finished: fin,
      );
      expect(progressText(d(0.999)), 'Finished');
      expect(progressText(d(0.5, fin: true)), 'Finished');
      expect(progressText(d(0.5)), '50% read');
      expect(isFinished(d(0.994)), isFalse);
    });
    test('percentages from the job message\'s count', () {
      expect(
        exportDoneText(message: 'synthesizing 2537/5510 chunks', fraction: 0.4),
        '46% done',
      );
      expect(exportDoneText(fraction: 0.4), '40% done');
      expect(
        exportProgressText(
          stage: 'synthesizing',
          message: 'synthesizing 120/541 chunks',
          fraction: 0,
        ),
        'Generating audio (22%)',
      );
      expect(
        exportProgressText(
          stage: 'decoding',
          message: 'decoding 10/50 chunks',
          fraction: 0.9,
        ),
        'Putting the file together (90%)',
      );
    });
  });
}
