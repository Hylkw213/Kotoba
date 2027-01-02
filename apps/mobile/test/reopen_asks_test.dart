// #215: a book opened again while it is still loaded (its player screen was
// closed, the book kept in the mini player) didn't ask about the computer's
// newer place: PlayerHost handed back the loaded controller, and only a
// fresh load asked.
import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/player/mini_player.dart';
import 'package:kotoba_companion/player/player_controller.dart';
import 'package:kotoba_companion/player/player_host.dart';
import 'package:kotoba_companion/player/player_screen.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/protocol/kotoba_api.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/storage/download.dart';
import 'package:kotoba_companion/storage/stores.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'player_test.dart' show FakeBackend;
import 'widget_test.dart' show makeDeps;

/// The computer's view of the book, changed by the test.
class _DocApi extends KotobaApi {
  _DocApi(this.doc) : super();
  DocSummary doc;
  @override
  Future<DocSummary> getDoc(String id) async => doc;
}

DocSummary _at(String sentence, String activeAt) => DocSummary(
  id: 'doc-a',
  title: 'Book',
  filename: 'a.m4b',
  format: 'm4b',
  status: 'ready',
  hasCover: false,
  positionSentenceId: sentence,
  lastActiveAt: activeAt,
);

/// A player with a book of 100 s, last at 10 s on this phone, and the
/// computer's view of it.
Future<(PlayerHost, Download, _DocApi, AppState)> _book() async {
  SharedPreferences.setMockInitialValues({});
  final prefs = await SharedPreferences.getInstance();
  final dir = await Directory.systemTemp.createTemp('reopen');
  addTearDown(() => dir.delete(recursive: true));
  // A 100 s book: s1 is its first half, s2 its second.
  final tl = File('${dir.path}/timeline.json');
  await tl.writeAsString(
    jsonEncode({
      'duration_ms': 100000,
      'chapters': [],
      'segments': [
        {'chunk_id': 'c1', 'sentence_id': 's1', 'start_ms': 0, 'end_ms': 50000},
        {
          'chunk_id': 'c2',
          'sentence_id': 's2',
          'start_ms': 50000,
          'end_ms': 100000,
        },
      ],
    }),
  );
  final d = Download(
    exportId: 'reopen-a',
    docId: 'doc-a',
    docTitle: 'Book',
    format: 'm4b',
    filename: 'a.m4b',
    path: '${dir.path}/a.m4b',
    sizeBytes: 1,
    downloadedAt: DateTime(2026),
    timelinePath: tl.path,
  );
  // The phone's place: 10 s, saved at 10:00. The computer's: 0 s, at 9:00.
  final store = PlayerStore(prefs);
  await store.savePosition('reopen-a', 10000, DateTime.utc(2026, 12, 22, 10));
  final api = _DocApi(_at('s1', '2026-12-22T09:00:00+00:00'));
  final app = AppState(
    desktopStore: DesktopStore(prefs),
    credentialStore: MemoryCredentialStore(),
  );
  app.status = ConnStatus.connected;
  app.api = api;
  final host = PlayerHost(
    app: app,
    store: store,
    backendFactory: () =>
        FakeBackend()..duration = const Duration(seconds: 100),
  );
  addTearDown(host.close);
  return (host, d, api, app);
}

void main() {
  test('opening a loaded book again asks when the computer moved on '
      'since the phone saved its place', () async {
    final (host, d, api, _) = await _book();
    final c = await host.open(d, preview: true);
    expect(c.positionMs, 10000);
    expect(c.choice, isNull); // 10 s apart: nothing to ask

    // Its screen is closed; the book stays loaded. On the computer, the
    // place moves to the second half, after the phone's save.
    api.doc = _at('s2', '2026-12-22T10:05:00+00:00');
    final again = await host.open(d, preview: true);
    expect(again, same(c));
    await pumpEventQueue();
    expect(c.choice, isNotNull);
    expect(c.choice!.desktopNewer, isTrue);
    expect(c.choice!.desktopMs, 50000);
    expect(c.choice!.phoneMs, 10000);
  });

  group('from the mini player', () {
    Future<void> tap(WidgetTester t, String key) async {
      await t.tap(find.byKey(Key(key)));
      for (var i = 0; i < 6; i++) {
        await t.runAsync(
          () => Future<void>.delayed(const Duration(milliseconds: 5)),
        );
        await t.pump(const Duration(milliseconds: 100));
      }
    }

    /// The book was played on the phone and is paused; then the computer
    /// went on to its second half. [pageFirst]: with its page open.
    Future<PlayerController> paused(
      WidgetTester t, {
      bool pageFirst = false,
    }) async {
      final (host, d, api, app) = (await t.runAsync(_book))!;
      final base = await makeDeps(ConnStatus.connected);
      final c = (await t.runAsync(() => host.open(d)))!;
      c.hasPlayed = true;
      await t.pumpWidget(
        Deps(
          app: app,
          downloads: base.downloads,
          uploads: base.uploads,
          tracker: base.tracker,
          player: host,
          child: const MaterialApp(
            home: Scaffold(bottomNavigationBar: MiniPlayer()),
          ),
        ),
      );
      if (pageFirst) await tap(t, 'mini-title');
      api.doc = _at('s2', '2026-12-22T10:05:00+00:00');
      return c;
    }

    testWidgets('its page asks', (t) async {
      final c = await paused(t);
      await tap(t, 'mini-title');
      expect(find.byType(PlayerScreen), findsOneWidget);
      expect(c.choice?.desktopMs, 50000);
      await t.pumpWidget(const SizedBox());
    });

    testWidgets('Play asks first, and plays once that was seen', (t) async {
      final c = await paused(t);
      await tap(t, 'mini-play-pause');
      expect(c.playing, isFalse);
      expect(c.choice?.desktopMs, 50000);
      expect(find.byType(PlayerScreen), findsOneWidget);
      await tap(t, 'player-close');
      await tap(t, 'mini-play-pause');
      expect(c.playing, isTrue);
      expect(find.byType(PlayerScreen), findsNothing);
      await tap(t, 'mini-play-pause');
      expect(c.playing, isFalse);
      await t.pumpWidget(const SizedBox());
    });

    testWidgets("once answered it isn't asked again for the same place", (
      t,
    ) async {
      final c = await paused(t);
      await tap(t, 'mini-play-pause');
      await tap(t, 'choice-phone');
      expect(c.choice, isNull);
      await tap(t, 'player-close');
      await tap(t, 'mini-play-pause');
      expect(c.choice, isNull);
      expect(c.playing, isTrue);
      expect(c.positionMs, lessThan(50000));
      await tap(t, 'mini-play-pause');
      await t.pumpWidget(const SizedBox());
    });

    testWidgets('a page that was left open asks at Play', (t) async {
      final c = await paused(t, pageFirst: true);
      expect(c.choice, isNull);
      await tap(t, 'play-pause');
      expect(c.playing, isFalse);
      expect(find.byKey(const Key('position-choice')), findsOneWidget);
      await tap(t, 'choice-phone');
      await tap(t, 'play-pause');
      expect(c.playing, isTrue);
      await tap(t, 'play-pause');
      await t.pumpWidget(const SizedBox());
    });
  });
}
