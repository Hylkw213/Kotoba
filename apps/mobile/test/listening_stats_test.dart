import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/player/listening_watcher.dart';
import 'package:kotoba_companion/player/logic/listening_session.dart';
import 'package:kotoba_companion/player/player_host.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/protocol/kotoba_api.dart';
import 'package:kotoba_companion/protocol/listening_session.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/screens/listening_settings_screen.dart';
import 'package:kotoba_companion/state/app_state.dart' show ConnStatus;
import 'package:kotoba_companion/state/listening_repository.dart';
import 'package:kotoba_companion/storage/listening_store.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'player_test.dart' show FakeBackend, makeController;
import 'widget_test.dart' show makeDeps;

class DesktopApi extends KotobaApi {
  DesktopApi() : super();
  final Map<String, PhoneSession> rows = {};
  bool down = false;
  ApiException? refused;
  int posts = 0;

  @override
  Future<void> postListeningSession(PhoneSession s) async {
    if (down) throw const FormatException('offline');
    posts++;
    if (refused != null) throw refused!;
    rows[s.id] = s; // the desktop upserts by id
  }
}

void main() {
  group('ListeningSessionTracker', () {
    late List<PhoneSession> out;
    late ListeningSessionTracker t;
    var n = 0;
    var now = DateTime.utc(2026, 11, 29, 10);
    String? device;

    setUp(() {
      out = [];
      n = 0;
      now = DateTime.utc(2026, 11, 29, 10);
      device = 'dev1';
      t = ListeningSessionTracker(
        newId: () => 'id-${++n}',
        deviceId: () => device,
        onSession: out.add,
      );
    });

    SessionSample play({
      String doc = 'a',
      double speed = 1,
      String? sentence = 'b0:s0',
    }) => SessionSample(
      docId: doc,
      playing: true,
      ended: false,
      sentenceId: sentence,
      speed: speed,
    );
    SessionSample pause({String doc = 'a', bool ended = false}) =>
        SessionSample(docId: doc, playing: false, ended: ended);

    void run(SessionSample s, int seconds) {
      for (var i = 0; i < seconds; i++) {
        now = now.add(const Duration(seconds: 1));
        t.update(s, now);
      }
    }

    test('counts wall-clock time and content time at speed', () {
      t.update(play(speed: 2), now);
      run(play(speed: 2), 30);
      run(pause(), 1);
      expect(out.last.listenedS, 30);
      expect(out.last.contentS, 60);
      expect(out.last.device, 'phone:dev1');
      expect(out.last.docId, 'a');
    });

    test('flushes every minute and on pause, always the same id', () {
      t.update(play(), now);
      run(play(), 61);
      expect(out, hasLength(1));
      run(play(), 10);
      run(pause(), 1);
      expect(out, hasLength(2));
      expect({for (final s in out) s.id}, hasLength(1));
      expect(out[1].listenedS, greaterThan(out[0].listenedS));
    });

    test('a short pause continues; a pause over two minutes ends it', () {
      t.update(play(), now);
      run(play(), 20);
      run(pause(), 60);
      run(play(), 20);
      run(pause(), 1);
      expect({for (final s in out) s.id}, hasLength(1));
      expect(out.last.listenedS, 39);

      run(pause(), 121);
      run(play(), 20);
      run(pause(), 1);
      expect({for (final s in out) s.id}, hasLength(2));
    });

    test('endedAt is when playback last ran, not when the gap expired', () {
      t.update(play(), now);
      run(play(), 30);
      final stopped = now;
      run(pause(), 130);
      expect(DateTime.parse(out.last.endedAt), stopped);
    });

    test('a book switch ends one session and starts the next', () {
      t.update(play(), now);
      run(play(), 20);
      run(play(doc: 'b', sentence: 'b1:s0'), 20);
      run(pause(doc: 'b'), 1);
      final byDoc = {for (final s in out) s.docId: s};
      expect(byDoc['a']!.listenedS, 20);
      expect(byDoc['b']!.listenedS, 19);
      expect(byDoc['a']!.id, isNot(byDoc['b']!.id));
    });

    test('blips under the minimum are dropped', () {
      t.update(play(), now);
      run(play(), 3);
      run(pause(), 130);
      expect(out, isEmpty);
    });

    test('reaching the end flags the session and closes it', () {
      t.update(play(), now);
      run(play(sentence: 'b9:s9'), 30);
      run(pause(), 1); // playing goes false first
      run(pause(ended: true), 1); // then the state turns "completed"
      expect(out.last.reachedEnd, isTrue);
      expect(out.last.startSentenceId, 'b0:s0');
      expect(out.last.endSentenceId, 'b9:s9');
      final id = out.last.id;
      run(play(), 20);
      run(pause(), 1);
      expect(out.last.id, isNot(id));
      expect(out.last.reachedEnd, isFalse);
    });

    test('endNow reports immediately, once', () {
      t.update(play(), now);
      run(play(), 12);
      t.endNow(now);
      expect(out.last.listenedS, 12);
      final n0 = out.length;
      t.endNow(now);
      expect(out, hasLength(n0));
    });

    test('flushNow reports without ending', () {
      t.update(play(), now);
      run(play(), 12);
      t.flushNow(now);
      expect(out, hasLength(1));
      run(play(), 5);
      run(pause(), 1);
      expect(out.last.id, out.first.id);
      expect(out.last.listenedS, 17);
    });

    test('records nothing while unpaired', () {
      device = null;
      t.update(play(), now);
      run(play(), 20);
      t.endNow(now);
      expect(out, isEmpty);
    });

    test("unpaired, the phone's own books do count", () {
      device = null;
      SessionSample own() => const SessionSample(
        docId: 'phone-1',
        playing: true,
        ended: false,
        sentenceId: 'b0:s1',
        speed: 1,
      );
      t.update(own(), now);
      run(own(), 20);
      t.endNow(now);
      expect(out.last.docId, 'phone-1');
      expect(out.last.listenedS, 20);
    });

    test('a huge gap between samples is capped', () {
      t.update(play(), now);
      now = now.add(const Duration(hours: 3));
      t.update(play(), now);
      t.endNow(now);
      expect(out.last.listenedS, 30);
    });
  });

  group('summaries', () {
    PhoneSession at(DateTime start, double s) => PhoneSession(
      id: '${start.microsecondsSinceEpoch}',
      docId: 'a',
      device: 'phone:x',
      startedAt: start.toUtc().toIso8601String(),
      endedAt: start.toUtc().toIso8601String(),
      listenedS: s,
      contentS: s,
    );

    test('today and the last 7 days, by local day', () {
      final now = DateTime(2026, 11, 29, 15);
      final sum = summarize([
        at(DateTime(2026, 11, 29, 1), 600),
        at(DateTime(2026, 11, 28, 23, 59), 300),
        at(DateTime(2026, 11, 23, 12), 100), // 6 days ago: inside
        at(DateTime(2026, 11, 22, 12), 999), // 7 days ago: outside
      ], now);
      expect(sum.todayS, 600);
      expect(sum.weekS, 1000);
      expect(summarize([], now).isEmpty, isTrue);
    });

    test('formats durations', () {
      expect(formatListening(0), '0 min');
      expect(formatListening(20), '<1 min');
      expect(formatListening(90), '2 min');
      expect(formatListening(3600), '1 h');
      expect(formatListening(3900), '1 h 05 min');
    });

    test('prune keeps pending and recent sessions only', () {
      final now = DateTime(2026, 11, 29);
      final old = at(DateTime(2026, 11, 1), 60).copyWith(dirty: false);
      final oldPending = at(DateTime(2026, 11, 2), 60);
      final recent = at(DateTime(2026, 11, 28), 60).copyWith(dirty: false);
      expect(pruneSessions([old, oldPending, recent], now), [
        oldPending,
        recent,
      ]);
    });
  });

  group('ListeningRepository', () {
    late SharedPreferences prefs;
    late DesktopApi api;
    late bool connected;
    var clock = DateTime.utc(2026, 11, 29, 12);

    ListeningRepository make() => ListeningRepository(
      store: ListeningStore(prefs),
      api: () => connected ? api : null,
      now: () => clock,
    );

    PhoneSession session(String id, {double s = 60, String? ended}) =>
        PhoneSession(
          id: id,
          docId: 'a',
          device: 'phone:x',
          startedAt: '2026-11-29T11:00:00.000Z',
          endedAt: ended ?? '2026-11-29T11:01:00.000Z',
          listenedS: s,
          contentS: s,
        );

    setUp(() async {
      SharedPreferences.setMockInitialValues({});
      prefs = await SharedPreferences.getInstance();
      api = DesktopApi();
      connected = false;
    });

    test('records offline, survives a restart, syncs on connect', () async {
      final repo = make()..record(session('s1'));
      expect(repo.hasPending, isTrue);
      expect(api.rows, isEmpty);

      final restarted = make();
      expect(restarted.hasPending, isTrue);
      connected = true;
      await restarted.sync();
      expect(api.rows.keys, ['s1']);
      expect(restarted.hasPending, isFalse);
      // Still counted in the summary after it synced.
      expect(restarted.summary.weekS, 60);
    });

    test('a growing session is one row, never double counted', () async {
      connected = true;
      final repo = make();
      repo.record(session('s1', s: 60));
      await repo.sync();
      repo.record(session('s1', s: 120, ended: '2026-11-29T11:02:00.000Z'));
      await repo.sync();
      expect(api.rows, hasLength(1));
      expect(api.rows['s1']!.listenedS, 120);
      expect(repo.summary.weekS, 120);
      await repo.sync(); // nothing pending: no more posts
      final posts = api.posts;
      await repo.sync();
      expect(api.posts, posts);
    });

    test('a failed push stays pending and is retried', () async {
      connected = true;
      api.down = true;
      final repo = make()..record(session('s1'));
      await repo.sync();
      expect(repo.hasPending, isTrue);
      api.down = false;
      await repo.sync();
      expect(repo.hasPending, isFalse);
      expect(api.rows, hasLength(1));
    });

    test('listening to a book in the computer\'s Trash waits while the phone '
        'has the book, at most 30 days', () async {
      var onPhone = true;
      final repo = ListeningRepository(
        store: ListeningStore(prefs),
        api: () => connected ? api : null,
        onPhone: (id) => onPhone,
        now: () => clock,
      );
      addTearDown(() => clock = DateTime.utc(2026, 11, 29, 12));
      repo
        ..record(session('s1'))
        ..record(session('s2'));
      await repo.sync(); // offline
      connected = true;
      api.refused = ApiException(404, 'no such doc');
      await repo.sync();
      expect(repo.hasPending, isTrue);
      expect(api.posts, 1); // one answer says it for the whole book
      api.refused = null; // restored
      await repo.sync();
      expect(api.rows.keys, ['s1', 's2']);
      expect(repo.hasPending, isFalse);

      api.refused = ApiException(404, 'no such doc');
      repo.record(session('s3'));
      await repo.sync();
      expect(repo.hasPending, isTrue);
      clock = clock.add(const Duration(days: 31));
      await repo.sync();
      expect(repo.hasPending, isFalse);

      clock = DateTime.utc(2026, 11, 29, 12);
      onPhone = false;
      repo.record(session('s4'));
      await repo.sync();
      expect(repo.hasPending, isFalse);
    });

    test('clear forgets everything', () async {
      final repo = make()..record(session('s1'));
      await repo.clear();
      expect(repo.summary.isEmpty, isTrue);
      expect(make().hasPending, isFalse);
    });
  });

  group('ListeningWatcher', () {
    test('records a real controller playing, then the book closing', () async {
      final deps = await makeDeps(ConnStatus.searching);
      final prefs = await SharedPreferences.getInstance();
      var now = DateTime.utc(2026, 11, 29, 10);
      final repo = ListeningRepository(
        store: ListeningStore(prefs),
        api: () => null,
        now: () => now,
      );
      final host = PlayerHost(app: deps.app, store: PlayerStore(prefs));
      final w = ListeningWatcher(
        host: host,
        repository: repo,
        deviceId: () => 'dev1',
        newId: () => 'sess-1',
        now: () => now,
        interval: const Duration(days: 1), // samples come from the controller
      )..start(observeLifecycle: false);
      addTearDown(w.dispose);

      final b = FakeBackend();
      final c = await makeController(b);
      host.current = c;
      host.notifyListeners();

      await c.play();
      await Future<void>.delayed(Duration.zero);
      for (var i = 0; i < 20; i++) {
        now = now.add(const Duration(seconds: 1));
        b.emitPosition(1000 * (i + 1));
      }
      await c.pause();
      await Future<void>.delayed(Duration.zero);
      expect(repo.hasPending, isTrue);
      expect(repo.summary.weekS, inInclusiveRange(15, 21));

      host.current = null; // the book is closed
      host.notifyListeners();
      expect(repo.hasPending, isTrue);
    });
  });

  testWidgets('settings shows today / this week and clears on confirm', (
    tester,
  ) async {
    final deps = await makeDeps(ConnStatus.searching);
    final prefs = await SharedPreferences.getInstance();
    final now = DateTime.now();
    final repo =
        ListeningRepository(store: ListeningStore(prefs), api: () => null)
          ..record(
            PhoneSession(
              id: 's1',
              docId: 'a',
              device: 'phone:x',
              startedAt: now.toUtc().toIso8601String(),
              endedAt: now.toUtc().toIso8601String(),
              listenedS: 1500,
              contentS: 1500,
            ),
          );
    await tester.pumpWidget(
      MaterialApp(
        home: Deps(
          app: deps.app,
          downloads: deps.downloads,
          uploads: deps.uploads,
          tracker: deps.tracker,
          child: Scaffold(body: ListeningStatsTile(repository: repo)),
        ),
      ),
    );
    expect(find.textContaining('Today 25 min'), findsOneWidget);
    expect(find.textContaining('Last 7 days 25 min'), findsOneWidget);

    await tester.tap(find.byKey(const Key('listening-clear')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('listening-clear-confirm')));
    await tester.pumpAndSettle();
    expect(find.text('Nothing yet this week'), findsOneWidget);
    expect(find.byKey(const Key('listening-clear')), findsNothing);
  });
}
