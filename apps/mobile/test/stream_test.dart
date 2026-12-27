import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/player/audio_backend.dart';
import 'package:kotoba_companion/player/audio_handler.dart';
import 'package:kotoba_companion/player/logic/stream_plan.dart';
import 'package:kotoba_companion/player/logic/timeline_map.dart';
import 'package:kotoba_companion/player/player_controller.dart';
import 'package:kotoba_companion/player/player_screen.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/player/stream_backend.dart';

import 'dart:typed_data';

import 'package:kotoba_companion/protocol/book_text.dart';
import 'package:kotoba_companion/protocol/kotoba_api.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/protocol/stream_source.dart';
import 'package:kotoba_companion/storage/download.dart';
import 'package:shared_preferences/shared_preferences.dart';

StreamChunk chunk(int i, int chars) => StreamChunk(
  id: 'chunk-${i.toString().padLeft(5, '0')}',
  index: i,
  sentenceIds: ['s${i}a', 's${i}b'],
  textLength: chars,
  // chunks 0-1: Cover-less front matter chapter, 2-3: chapter two, 4: untitled
  chapterId: i < 2 ? 'ch-1' : (i < 4 ? 'ch-2' : 'ch-3'),
);

final chunks = [for (var i = 0; i < 5; i++) chunk(i, 150)];

DocSummary docAt(String? sentence, [double off = 0]) => DocSummary(
  id: 'd1',
  title: 'Book',
  filename: 'b.epub',
  format: 'epub',
  status: 'ready',
  hasCover: false,
  positionSentenceId: sentence,
  positionOffsetS: off,
);

void main() {
  group('StreamTimeline chapters', () {
    const chs = [
      BookChapter(id: 'ch-0', title: 'Cover', hasContent: false),
      BookChapter(id: 'ch-1', title: 'Opening'),
      BookChapter(id: 'ch-2', title: 'Chapter 2'),
      BookChapter(id: 'ch-3', title: '', hasContent: true),
    ];

    test('start at their first chunk; empty and untitled are skipped', () {
      final t = StreamTimeline(chunks, [10, 10, 10, 10, 10], chapters: chs);
      final c = t.timelineChapters();
      expect(c.map((x) => x.title), ['Opening', 'Chapter 2']);
      expect(c[0].startMs, 0);
      expect(c[0].endMs, 20000);
      expect(c[1].startMs, 20000);
      expect(c[1].endMs, 50000); // the untitled run belongs to chapter 2
      expect(t.toTimeline('d1').chapters, hasLength(2));
    });

    test('none without book text', () {
      expect(
        StreamTimeline(chunks, [10, 10, 10, 10, 10]).timelineChapters(),
        isEmpty,
      );
    });

    test(
      'the controller shows the chapter and can jump (streams too)',
      () async {
        SharedPreferences.setMockInitialValues({});
        final store = PlayerStore(await SharedPreferences.getInstance());
        final b = FakeStreamBackend()..withChapters(chs);
        final c = PlayerController(
          download: Download(
            exportId: 'stream-d1',
            docId: 'd1',
            docTitle: 'Book',
            format: 'stream',
            filename: '',
            path: '',
            sizeBytes: 0,
            downloadedAt: DateTime(2026),
          ),
          backend: b,
          store: store,
        );
        addTearDown(c.close);
        await c.init();
        expect(c.isStream, isTrue);
        expect(c.hasChapters, isTrue);
        expect(c.chapterTitle, 'Opening');
        await c.jumpToChapter(1);
        expect(c.positionMs, 20000);
        expect(c.chapterTitle, 'Chapter 2');
      },
    );
  });

  group('StreamTimeline', () {
    test('real durations where known, estimated from text elsewhere', () {
      // 150 chars in 10 s => 15 chars/s; unknown 150-char chunks ~ 10 s.
      final t = StreamTimeline(chunks, [10, 10, null, null, null]);
      expect(t.charsPerSecond, closeTo(15, 0.01));
      expect(t.startMs(1), 10000);
      expect(t.startMs(2), 20000);
      expect(t.endMs(2), 30000);
      expect(t.totalMs, 50000);
      expect(t.isKnown(1), isTrue);
      expect(t.isKnown(2), isFalse);
    });

    test('the average rate of the known chunks drives the estimate', () {
      final t = StreamTimeline(chunks, [5, null, null, null, null]); // 30 c/s
      expect(t.startMs(1), 5000);
      expect(t.endMs(1) - t.startMs(1), 5000);
    });

    test('nothing known: default rate; short durations never collapse', () {
      final t = StreamTimeline([chunk(0, 0), chunk(1, 150)], const []);
      expect(t.charsPerSecond, defaultCharsPerSecond);
      expect(t.endMs(0) - t.startMs(0), 500);
      expect(t.endMs(1) - t.startMs(1), 10000);
    });

    test('locate maps time to chunk + offset and clamps', () {
      final t = StreamTimeline(chunks, [10, 10, 10, 10, 10]);
      expect(t.locate(-5).index, 0);
      expect(t.locate(0).offsetMs, 0);
      final p = t.locate(25500);
      expect(p.index, 2);
      expect(p.offsetMs, 5500);
      expect(t.locate(10000).index, 1); // boundary belongs to the next
      final end = t.locate(999999);
      expect(end.index, 4);
    });

    test('toTimeline mirrors chunks as segments, no chapters', () {
      final t = StreamTimeline(chunks, [10, 10, 10, 10, 10]);
      final tl = t.toTimeline('d1');
      expect(tl.chapters, isEmpty);
      expect(tl.durationMs, 50000);
      expect(tl.segments[2].chunkId, 'chunk-00002');
      expect(tl.segments[2].sentenceId, 's2a');
      expect(tl.segments[2].startMs, 20000);
      expect(TimelineMap(tl).hasChapters, isFalse);
    });
  });

  group('streamStartMs', () {
    final t = StreamTimeline(chunks, [10, 10, 10, 10, 10]);
    final map = TimelineMap(t.toTimeline('d1'));
    test('desktop position maps to its chunk plus the offset', () {
      expect(streamStartMs(map, docAt('s2b', 3.5)), 23500);
    });
    test('offset is clamped into the chunk', () {
      expect(streamStartMs(map, docAt('s2a', 99)), 30000);
    });
    test('no position / unknown sentence starts at the beginning', () {
      expect(streamStartMs(map, docAt(null)), 0);
      expect(streamStartMs(map, docAt('zzz')), 0);
      expect(streamStartMs(map, null), 0);
    });
  });

  group('chunksToPrioritize', () {
    test('next chunks that are not ready, in order, bounded', () {
      final many = [for (var i = 0; i < 20; i++) chunk(i, 100)];
      final ready = {many[3].id, many[5].id};
      final ids = chunksToPrioritize(many, 3, ready, ahead: 4);
      expect(ids, [many[4].id, many[6].id]);
    });
    test('stops at the end of the book and tolerates a bad start', () {
      expect(chunksToPrioritize(chunks, 3, {}, ahead: 10).length, 2);
      expect(chunksToPrioritize(chunks, 99, {}), isEmpty);
      expect(chunksToPrioritize(chunks, -4, {}, ahead: 2).length, 2);
    });
    test('everything ready: nothing to ask for', () {
      expect(chunksToPrioritize(chunks, 0, {for (final c in chunks) c.id}), []);
    });
  });

  test('poll backoff grows and caps', () {
    expect(
      [for (var i = 0; i < 6; i++) pollDelay(i).inSeconds],
      [1, 2, 3, 5, 5, 5],
    );
  });

  test('status texts', () {
    expect(streamStatusMessage(StreamStatus.ok), isNull);
    expect(streamStatusMessage(StreamStatus.waiting), contains('Waiting'));
    expect(streamStatusMessage(StreamStatus.offline), contains('connection'));
    expect(readyOnComputerText(0.234), '23% ready on your computer');
    expect(readyOnComputerText(0.001), '1% ready on your computer');
    expect(readyOnComputerText(0), '0% ready on your computer');
    expect(readyOnComputerText(1), 'Fully ready on your computer');
  });

  group('ApiChunkSource', () {
    final doc = DocSummary(
      id: 'd1',
      title: 'Book',
      filename: 'b.epub',
      format: 'epub',
      status: 'ready',
      hasCover: false,
      engineId: 'kokoro',
      voiceId: 'af_heart',
    );

    test('not connected is StreamOffline', () async {
      final src = ApiChunkSource(api: () => null, doc: doc);
      expect(src.chunkAudio('chunk-00000'), throwsA(isA<StreamOffline>()));
    });

    test(
      '404 is "not ready" (null), 410 is ChunkFailed, I/O is offline',
      () async {
        final api = _FakeChunkApi();
        Object? noted;
        final src = ApiChunkSource(
          api: () => api,
          doc: doc,
          onTransportError: (e) => noted = e,
        );
        api.next = null;
        expect(await src.chunkAudio('c1'), isNull);
        api.next = Uint8List.fromList([1, 2]);
        expect((await src.chunkAudio('c1'))!.length, 2);
        expect(api.last, ['d1', 'c1', 'kokoro', 'af_heart']);
        api.fail = ApiException(410, '{"status":"failed"}');
        await expectLater(src.chunkAudio('c1'), throwsA(isA<ChunkFailed>()));
        api.fail = ApiException(500, 'boom');
        await expectLater(src.chunkAudio('c1'), throwsA(isA<StreamOffline>()));
        api.fail = const SocketLikeError();
        await expectLater(src.chunkAudio('c1'), throwsA(isA<StreamOffline>()));
        expect(noted, isA<SocketLikeError>());
      },
    );
  });

  group('PlayerController streaming', () {
    Future<(PlayerController, FakeStreamBackend)> make({
      DocSummary? doc,
      Map<String, Object> prefs = const {},
    }) async {
      SharedPreferences.setMockInitialValues(prefs);
      final store = PlayerStore(await SharedPreferences.getInstance());
      final b = FakeStreamBackend();
      final c = PlayerController(
        download: Download(
          exportId: 'stream-d1',
          docId: 'd1',
          docTitle: 'Book',
          format: 'stream',
          filename: '',
          path: '',
          sizeBytes: 0,
          downloadedAt: DateTime(2026),
        ),
        backend: b,
        store: store,
        fetchDoc: () async => doc,
      );
      addTearDown(c.close);
      await c.init();
      return (c, b);
    }

    test('starts at the desktop position and has no chapters', () async {
      final (c, b) = await make(doc: docAt('s3a', 2));
      expect(c.isStream, isTrue);
      expect(c.hasChapters, isFalse);
      expect(c.durationMs, 50000);
      expect(b.position, const Duration(milliseconds: 32000));
      expect(c.positionMs, 32000);
      expect(c.choice, isNull); // no phone position: nothing to ask
    });

    test('a phone position far from the desktop asks; choosing the computer '
        'seeks there', () async {
      final (c, b) = await make(
        doc: docAt('s3a', 2),
        prefs: {'player.pos.stream-d1': '{"ms":1000,"at":1}'},
      );
      // The desktop wasn't active since: the phone's position wins.
      expect(b.position, const Duration(seconds: 1));
      expect(c.choice, isNotNull);
      expect(c.choice!.atDesktop, isFalse);
      expect(c.choice!.desktopMs, 32000);
      await c.choose(desktop: true);
      expect(b.position, const Duration(seconds: 32));
      expect(c.choice, isNull);
    });

    group('opened again while still loaded (#215)', () {
      // The phone saved 1 s at 10:00 UTC; the book opens there, since the
      // computer (at 3 s, close by) wasn't active after that.
      final savedAt = DateTime.utc(2026, 12, 22, 10).millisecondsSinceEpoch;
      DocSummary moved(String sentence, String activeAt) => DocSummary(
        id: 'd1',
        title: 'Book',
        filename: 'b.epub',
        format: 'epub',
        status: 'ready',
        hasCover: false,
        positionSentenceId: sentence,
        lastActiveAt: activeAt,
      );

      Future<(PlayerController, FakeStreamBackend, void Function(DocSummary))>
      loaded() async {
        SharedPreferences.setMockInitialValues({
          'player.pos.stream-d1': '{"ms":1000,"at":$savedAt}',
        });
        final store = PlayerStore(await SharedPreferences.getInstance());
        final b = FakeStreamBackend();
        var doc = moved('s0a', '2026-12-22T09:00:00+00:00');
        final c = PlayerController(
          download: Download(
            exportId: 'stream-d1',
            docId: 'd1',
            docTitle: 'Book',
            format: 'stream',
            filename: '',
            path: '',
            sizeBytes: 0,
            downloadedAt: DateTime(2026),
          ),
          backend: b,
          store: store,
          fetchDoc: () async => doc,
        );
        addTearDown(c.close);
        await c.init();
        expect(c.positionMs, 1000);
        expect(c.choice, isNull); // 1 s from the computer's place
        return (c, b, (DocSummary d) => doc = d);
      }

      test('asks when the computer moved on since the phone saved', () async {
        final (c, b, setDoc) = await loaded();
        // Later, on the computer: 40 s, after the phone's save.
        setDoc(moved('s4a', '2026-12-22T10:05:00+00:00'));
        await c.recheckDesktop();
        expect(c.choice, isNotNull);
        expect(c.choice!.desktopNewer, isTrue);
        expect(c.choice!.atDesktop, isFalse);
        expect(c.choice!.phoneMs, 1000);
        expect(c.choice!.desktopMs, 40000);
        await c.choose(desktop: true);
        expect(b.position, const Duration(seconds: 40));
        expect(c.choice, isNull);
      });

      test('does not ask when the phone saved after the computer', () async {
        final (c, _, setDoc) = await loaded();
        setDoc(moved('s4a', '2026-12-22T09:30:00+00:00'));
        await c.recheckDesktop();
        expect(c.choice, isNull);
      });

      test('does not ask while playing', () async {
        final (c, _, setDoc) = await loaded();
        await c.play();
        setDoc(moved('s4a', '2026-12-22T10:05:00+00:00'));
        await c.recheckDesktop();
        expect(c.choice, isNull);
      });

      test('does not ask when the places are close', () async {
        final (c, _, setDoc) = await loaded();
        setDoc(moved('s1a', '2026-12-22T10:05:00+00:00'));
        await c.recheckDesktop();
        expect(c.choice, isNull); // 10 s apart
      });
    });

    test('starts at 0 without a desktop position', () async {
      final (c, b) = await make();
      expect(b.position, Duration.zero);
      expect(c.positionMs, 0);
    });

    test('status changes reach the controller', () async {
      final (c, b) = await make();
      b.setStatus(StreamStatus.waiting);
      await Future<void>.delayed(Duration.zero);
      expect(c.streamMessage, contains('Waiting for your computer'));
      b.setStatus(StreamStatus.ok);
      await Future<void>.delayed(Duration.zero);
      expect(c.streamMessage, isNull);
    });

    test('a refined timeline updates duration and the segment map', () async {
      final (c, b) = await make();
      b.refine([20, 20, 20, 20, 20]);
      await Future<void>.delayed(Duration.zero);
      expect(c.durationMs, 100000);
      expect(c.map!.locate(45000)!.segment.chunkId, 'chunk-00002');
    });

    test('the lock screen gets the new length too', () async {
      final (c, b) = await make();
      final h = KotobaAudioHandler()..attach(c);
      addTearDown(() => h.attach(null));
      expect(h.mediaItem.value!.duration, const Duration(seconds: 50));
      b.refine([20, 20, 20, 20, 20]);
      await Future<void>.delayed(Duration.zero);
      expect(h.mediaItem.value!.duration, const Duration(seconds: 100));
    });

    testWidgets('player screen shows the waiting message and can pause', (
      tester,
    ) async {
      tester.view.physicalSize = const Size(800, 1800);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.reset);
      late PlayerController c;
      late FakeStreamBackend b;
      await tester.runAsync(() async {
        final r = await make();
        c = r.$1;
        b = r.$2;
      });
      await tester.pumpWidget(MaterialApp(home: PlayerScreen(controller: c)));
      await tester.pump();
      expect(find.byKey(const Key('stream-status')), findsNothing);
      await c.play();
      b.setState(BackendState.loading);
      b.setStatus(StreamStatus.waiting);
      await tester.pump();
      await tester.pump();
      expect(find.text('Waiting for your computer…'), findsOneWidget);
      // Still tappable to pause while waiting; no chapter controls.
      await tester.tap(find.byKey(const Key('play-pause')));
      await tester.pump();
      expect(b.playing, isFalse);
      expect(find.byKey(const Key('chapters')), findsNothing);
    });
  });
}

class FakeStreamBackend implements StreamingAudioBackend {
  final _pos = StreamController<Duration>.broadcast();
  final _playing = StreamController<bool>.broadcast();
  final _state = StreamController<BackendState>.broadcast();
  final _status = StreamController<StreamStatus>.broadcast();
  final _tl = StreamController<void>.broadcast();
  Duration position = Duration.zero;
  bool playing = false;
  double speed = 1;
  StreamTimeline _t = StreamTimeline(chunks, [10, 10, 10, 10, 10]);
  StreamStatus _s = StreamStatus.ok;

  @override
  Timeline get timeline => _t.toTimeline('d1');
  @override
  Stream<void> get timelineStream => _tl.stream;
  @override
  StreamStatus get status => _s;
  @override
  Stream<StreamStatus> get statusStream => _status.stream;
  @override
  Stream<Duration> get positionStream => _pos.stream;
  @override
  Stream<bool> get playingStream => _playing.stream;
  @override
  Stream<BackendState> get stateStream => _state.stream;

  void setStatus(StreamStatus s) {
    _s = s;
    _status.add(s);
  }

  void setState(BackendState s) => _state.add(s);

  void withChapters(List<BookChapter> c) {
    _t = StreamTimeline(chunks, [10, 10, 10, 10, 10], chapters: c);
  }

  void refine(List<double?> d) {
    _t = StreamTimeline(chunks, d, chapters: _t.chapters);
    _tl.add(null);
  }

  @override
  Future<Duration?> load(String path) async =>
      Duration(milliseconds: _t.totalMs);
  @override
  Future<void> play() async {
    playing = true;
    _playing.add(true);
  }

  @override
  Future<void> pause() async {
    playing = false;
    _playing.add(false);
  }

  @override
  Future<void> seek(Duration p) async {
    position = p;
    _pos.add(p);
  }

  @override
  Future<void> setSpeed(double s) async => speed = s;
  @override
  Future<void> setVolume(double v) async {}
  @override
  Future<void> dispose() async {}
}

class SocketLikeError implements Exception {
  const SocketLikeError();
}

class _FakeChunkApi extends KotobaApi {
  Uint8List? next;
  Object? fail;
  List<String>? last;

  @override
  Future<Uint8List?> chunkAudio(
    String docId,
    String chunkId,
    String engineId,
    String voiceId, {
    Duration stall = kStallTimeout,
  }) async {
    last = [docId, chunkId, engineId, voiceId];
    if (fail != null) throw fail!;
    return next;
  }
}
