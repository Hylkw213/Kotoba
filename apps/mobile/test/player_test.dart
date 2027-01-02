import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/player/audio_backend.dart';
import 'package:kotoba_companion/player/player_controller.dart';
import 'package:kotoba_companion/player/player_host.dart';
import 'package:kotoba_companion/player/player_screen.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/protocol/kotoba_api.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/storage/download.dart';
import 'package:shared_preferences/shared_preferences.dart';

class FakeBackend implements AudioBackend {
  final _pos = StreamController<Duration>.broadcast();
  final _playing = StreamController<bool>.broadcast();
  final _state = StreamController<BackendState>.broadcast();
  Duration position = Duration.zero;
  bool playing = false;
  double speed = 1, volume = 1;
  bool disposed = false;
  Duration duration = const Duration(seconds: 30);

  @override
  Stream<Duration> get positionStream => _pos.stream;
  @override
  Stream<bool> get playingStream => _playing.stream;
  @override
  Stream<BackendState> get stateStream => _state.stream;

  @override
  Future<Duration?> load(String path) async {
    _state.add(BackendState.ready);
    return duration;
  }

  @override
  Future<void> play() async {
    playing = true;
    _playing.add(true);
  }

  @override
  Future<void> pause() async {
    if (!playing) return;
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
  Future<void> setVolume(double v) async => volume = v;
  @override
  Future<void> dispose() async => disposed = true;

  void emitPosition(int ms) {
    position = Duration(milliseconds: ms);
    _pos.add(position);
  }
}

class FakeApi extends KotobaApi {
  FakeApi() : super();
  final puts = <List<Object>>[];
  @override
  Future<DocSummary> getDoc(String id) async => DocSummary(
    id: id,
    title: 't',
    filename: 'f',
    format: 'epub',
    status: 'ready',
    hasCover: false,
  );
  @override
  Future<void> putPosition(
    String docId,
    String sentenceId,
    double offsetS, {
    Duration Function()? age,
    int? atMs,
    CancelToken? cancel,
  }) async {
    puts.add([docId, sentenceId, offsetS]);
  }
}

const timeline = Timeline(
  exportId: 'e1',
  docId: 'd1',
  durationMs: 30000,
  chapters: [
    TimelineChapter('Intro', 0, 10000),
    TimelineChapter('Middle', 10000, 20000),
    TimelineChapter('Finale', 20000, 30000),
  ],
  segments: [
    TimelineSegment('c1', 's1', 0, 4000),
    TimelineSegment('c2', 's2', 5000, 9000),
    TimelineSegment('c3', 's3', 12000, 18000),
  ],
);

final download = Download(
  exportId: 'e1',
  docId: 'd1',
  docTitle: 'Moby Dick',
  format: 'm4b',
  filename: 'moby.m4b',
  path: '/nonexistent/moby.m4b',
  sizeBytes: 1,
  downloadedAt: DateTime(2026),
);

Future<PlayerController> makeController(
  FakeBackend b, {
  FakeApi? api,
  Future<DocSummary?> Function()? fetchDoc,
  Timeline? tl = timeline,
  Map<String, Object> prefsInit = const {},
  DateTime Function()? now,
}) async {
  SharedPreferences.setMockInitialValues(prefsInit);
  final store = PlayerStore(await SharedPreferences.getInstance());
  final c = PlayerController(
    now: now,
    download: download,
    backend: b,
    store: store,
    timeline: tl,
    syncer: PositionSyncer(store: store, api: () => api),
    fetchDoc: fetchDoc,
  );
  addTearDown(c.close);
  await c.init();
  return c;
}

Future<void> openScreen(WidgetTester tester, PlayerController c) async {
  tester.view.physicalSize = const Size(800, 1800);
  tester.view.devicePixelRatio = 1;
  addTearDown(tester.view.reset);
  await tester.pumpWidget(MaterialApp(home: PlayerScreen(controller: c)));
  await tester.pump();
}

void main() {
  testWidgets('shows title, chapter, times and toggles play/pause', (
    tester,
  ) async {
    final b = FakeBackend();
    final c = await makeController(b);
    await openScreen(tester, c);
    expect(find.text('Moby Dick'), findsWidgets);
    expect(find.text('Intro'), findsOneWidget);
    expect(find.text('0:00'), findsOneWidget);
    expect(find.text('-0:30'), findsOneWidget);
    expect(find.byIcon(Icons.play_arrow_rounded), findsOneWidget);

    await tester.tap(find.byKey(const Key('play-pause')));
    await tester.pump();
    expect(b.playing, isTrue);
    expect(find.byIcon(Icons.pause_rounded), findsOneWidget);

    b.emitPosition(12000);
    await tester.pump();
    expect(find.text('Middle'), findsOneWidget);
    expect(find.text('0:12'), findsOneWidget);
    expect(find.text('-0:18'), findsOneWidget);

    await tester.tap(find.byKey(const Key('play-pause')));
    await tester.pump();
    expect(b.playing, isFalse);
  });

  testWidgets('15 s back and forward, and no chapter buttons', (tester) async {
    final b = FakeBackend();
    final c = await makeController(b);
    await openScreen(tester, c);
    expect(find.byTooltip('Back 15 seconds'), findsOneWidget);
    expect(find.byTooltip('Forward 15 seconds'), findsOneWidget);
    expect(c.hasChapters, isTrue);
    expect(find.byTooltip('Previous chapter'), findsNothing);
    expect(find.byTooltip('Next chapter'), findsNothing);
    await tester.tap(find.byKey(const Key('skip-fwd')));
    await tester.pump();
    expect(b.position, const Duration(seconds: 15));
    await tester.tap(find.byKey(const Key('skip-back')));
    await tester.pump();
    expect(b.position, Duration.zero);
  });

  testWidgets('speed and sleep stay on screen and show what is set', (
    tester,
  ) async {
    final c = await makeController(FakeBackend());
    await openScreen(tester, c);
    expect(find.byKey(const Key('speed')), findsOneWidget);
    expect(find.byKey(const Key('sleep')), findsOneWidget);
    expect(
      find.descendant(
        of: find.byKey(const Key('speed')),
        matching: find.text('1.0×'),
      ),
      findsOneWidget,
    );
    expect(
      find.descendant(
        of: find.byKey(const Key('sleep')),
        matching: find.text('Sleep'),
      ),
      findsOneWidget,
    );
  });

  testWidgets('speed is chosen from steps and persisted per book', (
    tester,
  ) async {
    final b = FakeBackend();
    final c = await makeController(b);
    await openScreen(tester, c);
    await tester.tap(find.byKey(const Key('speed')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('speed-1.5')));
    await tester.pumpAndSettle();
    expect(b.speed, 1.5);
    expect(find.text('1.5×'), findsOneWidget);
    // The slider's − / + nudge by 0.05.
    await tester.tap(find.byKey(const Key('speed')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('speed-up')));
    await tester.pumpAndSettle();
    expect(b.speed, 1.55);
    await tester.tap(find.byKey(const Key('speed-down')));
    await tester.tap(find.byKey(const Key('speed-down')));
    await tester.pumpAndSettle();
    expect(b.speed, 1.45);
    await tester.tap(find.byKey(const Key('speed-1.5')));
    await tester.pumpAndSettle();
    expect(b.speed, 1.5);
    await tester.pumpWidget(const SizedBox());
    // A second controller for the same book restores it.
    final prefs = await SharedPreferences.getInstance();
    expect(PlayerStore(prefs).speed('e1'), 1.5);
    final b2 = FakeBackend();
    final store = PlayerStore(prefs);
    final c2 = PlayerController(download: download, backend: b2, store: store);
    addTearDown(c2.close);
    await c2.init();
    expect(b2.speed, 1.5);
  });

  testWidgets('chapter sheet highlights current and jumps on tap', (
    tester,
  ) async {
    final b = FakeBackend();
    final c = await makeController(b);
    b.emitPosition(15000);
    await tester.pump();
    await openScreen(tester, c);
    await tester.tap(find.byKey(const Key('chapters')));
    await tester.pumpAndSettle();
    expect(
      find.descendant(
        of: find.byType(BottomSheet),
        matching: find.text('Chapters'),
      ),
      findsOneWidget,
    ); // the sheet's title
    expect(
      tester.widget<ListTile>(find.byKey(const Key('chapter-1'))).selected,
      isTrue,
    );
    expect(
      tester.widget<ListTile>(find.byKey(const Key('chapter-0'))).selected,
      isFalse,
    );
    await tester.tap(find.byKey(const Key('chapter-2')));
    await tester.pumpAndSettle();
    expect(b.position, const Duration(seconds: 20));
    expect(find.text('Finale'), findsOneWidget);
  });

  testWidgets('sleep timer: set, shows remaining, cancel', (tester) async {
    final b = FakeBackend();
    final c = await makeController(b);
    await openScreen(tester, c);
    await tester.tap(find.byKey(const Key('sleep')));
    await tester.pumpAndSettle();
    expect(find.text('Sleep timer'), findsOneWidget);
    expect(find.byKey(const Key('sleep-running')), findsNothing);
    expect(find.byKey(const Key('sleep-cancel')), findsNothing);
    await tester.tap(find.byKey(const Key('sleep-15')));
    await tester.pumpAndSettle();
    expect(c.sleep.active, isTrue);
    expect(find.textContaining('14:'), findsOneWidget);
    await tester.tap(find.byKey(const Key('sleep')));
    await tester.pumpAndSettle();
    // What runs now, at the top of the sheet.
    expect(
      find.descendant(
        of: find.byKey(const Key('sleep-running')),
        matching: find.textContaining('Stops in 14:'),
      ),
      findsOneWidget,
    );
    await tester.tap(find.byKey(const Key('sleep-cancel')));
    await tester.pumpAndSettle();
    expect(c.sleep.active, isFalse);
    expect(find.text('Sleep'), findsOneWidget);
  });

  testWidgets('end-of-chapter sleep pauses and restores volume', (
    tester,
  ) async {
    final b = FakeBackend();
    final c = await makeController(b);
    await c.play();
    c.setSleepEndOfChapter(); // chapter 1 ends at 10 s
    b.emitPosition(8000); // 2 s left: fading
    await tester.pump(const Duration(milliseconds: 300));
    expect(b.volume, lessThan(0.5));
    b.emitPosition(9900);
    await tester.pump(const Duration(milliseconds: 300));
    await tester.pump();
    expect(b.playing, isFalse);
    expect(b.volume, 1.0);
    expect(c.sleep.active, isFalse);
  });

  testWidgets('no timeline: no chapter list, no sync', (tester) async {
    final b = FakeBackend();
    final api = FakeApi();
    final c = await makeController(b, api: api, tl: null);
    await openScreen(tester, c);
    expect(find.byKey(const Key('chapters')), findsNothing);
    await c.play();
    await c.pause();
    await tester.pump();
    expect(api.puts, isEmpty);
  });

  testWidgets('far-apart positions ask; choosing the computer seeks', (
    tester,
  ) async {
    final b = FakeBackend()..duration = const Duration(seconds: 60);
    final c = await makeController(
      b,
      tl: const Timeline(
        exportId: 'e1',
        docId: 'd1',
        durationMs: 60000,
        chapters: [
          TimelineChapter('Intro', 0, 30000),
          TimelineChapter('Late', 30000, 60000),
        ],
        segments: [
          TimelineSegment('c1', 's1', 0, 4000),
          TimelineSegment('c9', 's9', 40000, 50000),
        ],
      ),
      fetchDoc: () async => const DocSummary(
        id: 'd1',
        title: 'Moby Dick',
        filename: 'm.epub',
        format: 'epub',
        status: 'ready',
        hasCover: false,
        positionSentenceId: 's9',
        positionOffsetS: 2,
        lastActiveAt: '1970-01-01T00:00:00Z', // older than the local save
      ),
      prefsInit: {'player.pos.e1': '{"ms":1000,"at":1000}'},
    );
    await tester.pump();
    await openScreen(tester, c);
    expect(find.byKey(const Key('position-choice')), findsOneWidget);
    expect(find.text('Intro · 0:01'), findsOneWidget);
    expect(find.text('Late · 0:42'), findsOneWidget);
    // The phone saved after the desktop was last active.
    expect(find.byKey(const Key('choice-newer-phone')), findsOneWidget);
    expect(find.byKey(const Key('choice-newer-desktop')), findsNothing);
    expect(b.position, const Duration(seconds: 1));
    await tester.tap(find.byKey(const Key('choice-desktop')));
    await tester.pump();
    expect(b.position, const Duration(seconds: 42));
    expect(find.byKey(const Key('position-choice')), findsNothing);
    expect(find.text('You left off at Late · 0:42'), findsOneWidget);
  });

  testWidgets('a newer desktop position far behind still asks; '
      'choosing the phone goes back to it', (tester) async {
    final b = FakeBackend()..duration = const Duration(seconds: 60);
    final api = FakeApi();
    final c = await makeController(
      b,
      api: api,
      tl: const Timeline(
        exportId: 'e1',
        docId: 'd1',
        durationMs: 60000,
        chapters: [
          TimelineChapter('Intro', 0, 30000),
          TimelineChapter('Late', 30000, 60000),
        ],
        segments: [
          TimelineSegment('c1', 's1', 0, 4000),
          TimelineSegment('c9', 's9', 40000, 50000),
        ],
      ),
      fetchDoc: () async => const DocSummary(
        id: 'd1',
        title: 'Moby Dick',
        filename: 'm.epub',
        format: 'epub',
        status: 'ready',
        hasCover: false,
        positionSentenceId: 's1',
        positionOffsetS: 1,
        lastActiveAt: '2030-01-01T00:00:00Z', // newer than the local save
      ),
      prefsInit: {'player.pos.e1': '{"ms":45000,"at":1000}'},
    );
    await tester.pump();
    await openScreen(tester, c);
    // Newest still wins by default, but the player asks.
    expect(b.position, const Duration(seconds: 1));
    expect(find.byKey(const Key('position-choice')), findsOneWidget);
    expect(find.byKey(const Key('choice-newer-desktop')), findsOneWidget);
    await tester.tap(find.byKey(const Key('choice-phone')));
    await tester.pump();
    expect(b.position, const Duration(seconds: 45));
    expect(find.byKey(const Key('position-choice')), findsNothing);
  });

  testWidgets('choosing where the book already is just closes the question', (
    tester,
  ) async {
    final b = FakeBackend()..duration = const Duration(seconds: 60);
    final api = FakeApi();
    final c = await makeController(
      b,
      api: api,
      tl: const Timeline(
        exportId: 'e1',
        docId: 'd1',
        durationMs: 60000,
        chapters: [],
        segments: [
          TimelineSegment('c1', 's1', 0, 4000),
          TimelineSegment('c9', 's9', 40000, 50000),
        ],
      ),
      fetchDoc: () async => const DocSummary(
        id: 'd1',
        title: 'Moby Dick',
        filename: 'm.epub',
        format: 'epub',
        status: 'ready',
        hasCover: false,
        positionSentenceId: 's9',
        positionOffsetS: 2,
        lastActiveAt: '1970-01-01T00:00:00Z',
      ),
      prefsInit: {'player.pos.e1': '{"ms":1000,"at":1000}'},
    );
    await tester.pump();
    await openScreen(tester, c);
    await tester.tap(find.byKey(const Key('choice-phone')));
    await tester.pump();
    expect(b.position, const Duration(seconds: 1));
    expect(find.byKey(const Key('position-choice')), findsNothing);
    c.onBackground(); // saves and pushes, if the user had moved
    await tester.pump();
    expect(api.puts, isEmpty);
  });

  group('left-off line and marker', () {
    testWidgets('shown at a restored position, cleared after seeking away', (
      tester,
    ) async {
      final b = FakeBackend()..duration = const Duration(seconds: 30);
      final c = await makeController(
        b,
        prefsInit: {'player.pos.e1': '{"ms":12000,"at":1}'},
      );
      await openScreen(tester, c);
      expect(find.text('You left off at Middle · 0:12'), findsOneWidget);
      expect(find.byKey(const Key('left-off-marker')), findsOneWidget);
      expect(
        find.bySemanticsLabel('Left-off point, Middle · 0:12'),
        findsOneWidget,
      );
      await c.seekTo(25000);
      await tester.pump();
      expect(find.byKey(const Key('left-off-line')), findsNothing);
      expect(find.byKey(const Key('left-off-marker')), findsNothing);
    });

    testWidgets('absent when starting from the beginning', (tester) async {
      final b = FakeBackend();
      final c = await makeController(b);
      await openScreen(tester, c);
      expect(find.byKey(const Key('left-off-line')), findsNothing);
      expect(find.byKey(const Key('left-off-marker')), findsNothing);
    });

    testWidgets('asked whichever is newer, with the newer one marked', (
      tester,
    ) async {
      DocSummary doc(String active) => DocSummary(
        id: 'd1',
        title: 'Moby Dick',
        filename: 'm.epub',
        format: 'epub',
        status: 'ready',
        hasCover: false,
        positionSentenceId: 's9',
        positionOffsetS: 2,
        lastActiveAt: active,
      );
      const longTl = Timeline(
        exportId: 'e1',
        docId: 'd1',
        durationMs: 60000,
        chapters: [
          TimelineChapter('Intro', 0, 30000),
          TimelineChapter('Late', 30000, 60000),
        ],
        segments: [
          TimelineSegment('c1', 's1', 0, 4000),
          TimelineSegment('c9', 's9', 40000, 50000),
        ],
      );
      final prefs = {'player.pos.e1': '{"ms":1000,"at":1000}'};
      var b = FakeBackend();
      var c = await makeController(
        b,
        tl: longTl,
        prefsInit: prefs,
        fetchDoc: () async => doc('1970-01-01T00:00:00Z'),
      );
      await tester.pump();
      await openScreen(tester, c);
      expect(find.text('Late · 0:42'), findsOneWidget);
      expect(find.byKey(const Key('choice-newer-phone')), findsOneWidget);

      b = FakeBackend()..duration = const Duration(seconds: 60);
      c = await makeController(
        b,
        tl: longTl,
        prefsInit: prefs,
        fetchDoc: () async => doc('2030-01-01T00:00:00Z'),
      );
      await tester.pump();
      await openScreen(tester, c);
      // A newer desktop position is where the book opens, and the
      // player still asks.
      expect(b.position, const Duration(seconds: 42));
      expect(find.byKey(const Key('choice-newer-desktop')), findsOneWidget);
      expect(find.text('Intro · 0:01'), findsOneWidget);
    });
  });

  group('position persistence and sync', () {
    test('restores the saved position', () async {
      final b = FakeBackend();
      await makeController(
        b,
        prefsInit: {'player.pos.e1': '{"ms":12345,"at":1}'},
      );
      expect(b.position, const Duration(milliseconds: 12345));
    });

    test(
      'a file goes on where the streamed copy was, if that is newer',
      () async {
        Future<int> start(Map<String, String> places) async {
          final b = FakeBackend();
          await makeController(
            b,
            prefsInit: {
              for (final e in places.entries) 'player.pos.${e.key}': e.value,
            },
          );
          return b.position.inMilliseconds;
        }

        // The stream counts its own milliseconds: the sentence says where.
        const stream = '{"ms":99000,"at":5,"sid":"s3","off":1.5}';
        expect(await start({'stream-d1': stream}), 13500);
        expect(
          await start({'stream-d1': stream, 'e1': '{"ms":2000,"at":4}'}),
          13500,
        );
        expect(
          await start({'stream-d1': stream, 'e1': '{"ms":2000,"at":6}'}),
          2000,
        );
        // A place that isn't in this file.
        expect(
          await start({
            'stream-d1': '{"ms":99000,"at":5,"sid":"elsewhere","off":1.5}',
            'e1': '{"ms":2000,"at":4}',
          }),
          2000,
        );
      },
    );

    test('a place in a file is the place in its other copies too', () async {
      final b = FakeBackend();
      final c = await makeController(b);
      await c.play();
      b.emitPosition(6500);
      await Future<void>.delayed(Duration.zero);
      await c.pause();
      await Future<void>.delayed(Duration.zero);
      expect(c.store.position('e1')!.ms, 6500);
      final stream = c.store.position(PlayerHost.streamId('d1'))!;
      expect((stream.sentenceId, stream.offsetS), ('s2', 1.5));
    });

    test('pause pushes sentence + offset; chapter change pushes too', () async {
      final b = FakeBackend();
      final api = FakeApi();
      final c = await makeController(b, api: api);
      await c.play();
      b.emitPosition(6500);
      await Future<void>.delayed(Duration.zero);
      await c.pause();
      await Future<void>.delayed(Duration.zero);
      expect(api.puts.last, ['d1', 's2', 1.5]);
      b.emitPosition(10500); // crosses into chapter 2: gap -> s3 offset 0
      await Future<void>.delayed(Duration.zero);
      expect(api.puts.last, ['d1', 's3', 0.0]);
    });

    test(
      'offline pushes stay pending and flush when connected (latest wins)',
      () async {
        final b = FakeBackend();
        FakeApi? api;
        SharedPreferences.setMockInitialValues({});
        final store = PlayerStore(await SharedPreferences.getInstance());
        final syncer = PositionSyncer(store: store, api: () => api);
        final c = PlayerController(
          download: download,
          backend: b,
          store: store,
          timeline: timeline,
          syncer: syncer,
        );
        addTearDown(c.close);
        await c.init();
        await c.play();
        b.emitPosition(1000);
        await Future<void>.delayed(Duration.zero);
        await c.pause();
        await Future<void>.delayed(Duration.zero);
        await c.play();
        b.emitPosition(6000);
        await Future<void>.delayed(Duration.zero);
        await c.pause();
        await Future<void>.delayed(Duration.zero);
        expect(store.pending(), hasLength(1));
        expect(store.pending().single.sentenceId, 's2');

        api = FakeApi();
        await syncer.flush();
        expect(api.puts, [
          ['d1', 's2', 1.0],
        ]);
        expect(store.pending(), isEmpty);
      },
    );

    test('periodic save every 5 s while playing', () async {
      final b = FakeBackend();
      SharedPreferences.setMockInitialValues({});
      final store = PlayerStore(await SharedPreferences.getInstance());
      final c = PlayerController(
        download: download,
        backend: b,
        store: store,
        saveEvery: const Duration(milliseconds: 20),
      );
      addTearDown(c.close);
      await c.init();
      await c.play();
      b.emitPosition(7000);
      await Future<void>.delayed(const Duration(milliseconds: 60));
      expect(store.position('e1')!.ms, 7000);
    });
  });
  group('first play of a download starts at the desktop position', () {
    const longTl = Timeline(
      exportId: 'e1',
      docId: 'd1',
      durationMs: 60000,
      chapters: [TimelineChapter('Intro', 0, 60000)],
      segments: [
        TimelineSegment(
          'c1',
          'b2:s1',
          0,
          4000,
          sentenceIds: ['b2:s1', 'b2:s2'],
        ),
        TimelineSegment(
          'c9',
          'b233:s1',
          40000,
          50000,
          sentenceIds: ['b233:s1', 'b233:s2'],
        ),
      ],
    );
    DocSummary doc(String sid, double off, String at) => DocSummary(
      id: 'd1',
      title: 'Moby Dick',
      filename: 'm.epub',
      format: 'epub',
      status: 'ready',
      hasCover: false,
      positionSentenceId: sid,
      positionOffsetS: off,
      lastActiveAt: at,
    );

    test(
      'no local position: seeks to the mapped desktop time, no sync',
      () async {
        final b = FakeBackend()..duration = const Duration(seconds: 60);
        final api = FakeApi();
        final c = await makeController(
          b,
          api: api,
          tl: longTl,
          fetchDoc: () async => doc('b233:s1', 3, '2020-01-01T00:00:00Z'),
        );
        expect(b.position, const Duration(seconds: 43));
        expect(c.positionMs, 43000);
        expect(c.choice, isNull);
        // Opening / closing without playing must not touch the desktop.
        await c.pause();
        c.onBackground();
        await c.close();
        expect(api.puts, isEmpty);
      },
    );

    test('unmapped sentence falls to the next segment, not 0', () async {
      final b = FakeBackend()..duration = const Duration(seconds: 60);
      final c = await makeController(
        b,
        tl: longTl,
        fetchDoc: () async => doc('b100:s4', 0, '2020-01-01T00:00:00Z'),
      );
      expect(c.positionMs, 40000);
    });

    test('older desktop does not override a local position', () async {
      final b = FakeBackend()..duration = const Duration(seconds: 60);
      final c = await makeController(
        b,
        tl: longTl,
        prefsInit: {'player.pos.e1': '{"ms":5000,"at":1900000000000}'},
        fetchDoc: () async => doc('b233:s1', 0, '2020-01-01T00:00:00Z'),
      );
      expect(c.positionMs, 5000);
    });

    test('newer desktop overrides a local position', () async {
      final b = FakeBackend()..duration = const Duration(seconds: 60);
      final c = await makeController(
        b,
        tl: longTl,
        prefsInit: {'player.pos.e1': '{"ms":5000,"at":1000}'},
        fetchDoc: () async => doc('b233:s1', 0, '2030-01-01T00:00:00Z'),
      );
      expect(c.positionMs, 40000);
    });

    test('pushes every minute while playing, only when online', () async {
      final b = FakeBackend()..duration = const Duration(seconds: 60);
      FakeApi? api;
      SharedPreferences.setMockInitialValues({});
      final store = PlayerStore(await SharedPreferences.getInstance());
      final c = PlayerController(
        download: download,
        backend: b,
        store: store,
        timeline: longTl,
        syncer: PositionSyncer(store: store, api: () => api),
        fetchDoc: () async => doc('b233:s1', 0, '2020-01-01T00:00:00Z'),
        pushEvery: const Duration(milliseconds: 20),
      );
      addTearDown(c.close);
      await c.init();
      await c.play();
      // Offline: the tick skips, nothing is queued.
      await Future<void>.delayed(const Duration(milliseconds: 60));
      expect(store.pending(), isEmpty);
      // Online: the tick pushes without a pause.
      api = FakeApi();
      await Future<void>.delayed(const Duration(milliseconds: 60));
      expect(api.puts, isNotEmpty);
      // Paused: no more ticks.
      await c.pause();
      await pumpEventQueue();
      final n = api.puts.length;
      await Future<void>.delayed(const Duration(milliseconds: 60));
      expect(api.puts.length, n);
    });

    test('syncs only after the user plays', () async {
      final b = FakeBackend()..duration = const Duration(seconds: 60);
      final api = FakeApi();
      final c = await makeController(
        b,
        api: api,
        tl: longTl,
        fetchDoc: () async => doc('b233:s1', 0, '2020-01-01T00:00:00Z'),
      );
      await c.play();
      await c.pause();
      await pumpEventQueue();
      expect(api.puts, isNotEmpty);
      expect(api.puts.last[1], 'b233:s1');
    });
  });
}
