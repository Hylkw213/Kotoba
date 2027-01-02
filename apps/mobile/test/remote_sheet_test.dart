import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/connect/connect_service.dart';
import 'package:kotoba_companion/connect/connect_ui.dart';
import 'package:kotoba_companion/state/app_state.dart';

import 'connect_test.dart' show ConnApi, FakePlayer, settle;
import 'player_test.dart' show FakeBackend, makeController;
import 'widget_test.dart' show makeDeps;

void main() {
  /// A page with the computer's remote sheet open over it. Play here waits for
  /// [book], as for a computer that is slow to answer.
  Future<ConnApi> openSheet(WidgetTester t, {Completer<void>? book}) async {
    final base = await makeDeps(ConnStatus.connected);
    final api = ConnApi();
    final svc = ConnectService(
      api: () => api,
      isConnected: () => true,
      player: FakePlayer((_) async {
        await book?.future;
        return makeController(FakeBackend());
      }),
      desktopName: () => 'Studio',
      delay: (_) async {},
    );
    addTearDown(svc.dispose);
    await t.pumpWidget(
      Deps(
        app: base.app,
        downloads: base.downloads,
        uploads: base.uploads,
        tracker: base.tracker,
        connect: svc,
        child: MaterialApp(
          home: Scaffold(
            body: Builder(
              builder: (c) => TextButton(
                onPressed: () => showRemoteSheet(c),
                child: const Text('the page'),
              ),
            ),
          ),
        ),
      ),
    );
    svc.start();
    await t.runAsync(settle);
    api.send('desktop_now_playing', {
      'doc_id': 'd1',
      'title': 'Moby',
      'playing': true,
      'position_ms': 100000,
      'duration_ms': 1000000,
    });
    await t.runAsync(settle);
    await t.tap(find.text('the page'));
    await t.pumpAndSettle();
    return api;
  }

  final playHere = find.byKey(const Key('remote-play-here'));

  for (final (how, again) in [
    ('tapped twice', (WidgetTester t) => t.tap(playHere)),
    ('and Back', (WidgetTester t) => t.binding.handlePopRoute()),
  ]) {
    testWidgets('Play here $how closes the sheet, not the page under it', (
      t,
    ) async {
      final book = Completer<void>();
      await openSheet(t, book: book);
      await t.tap(playHere);
      await t.pump();
      await again(t);
      await t.pump();
      book.complete();
      await t.runAsync(settle);
      await t.pumpAndSettle();
      expect(playHere, findsNothing);
      expect(find.text('the page'), findsOneWidget);
    });
  }

  testWidgets('everything can be reached with the phone on its side', (
    t,
  ) async {
    t.view.physicalSize = const Size(780, 360);
    t.view.devicePixelRatio = 1;
    addTearDown(t.view.reset);
    await openSheet(t);
    expect(playHere.hitTestable(), findsNothing);
    await t.drag(find.byKey(const Key('remote-title')), const Offset(0, -250));
    await t.pumpAndSettle();
    await t.tap(playHere);
    await t.runAsync(settle);
    await t.pumpAndSettle();
    expect(playHere, findsNothing);
  });
}
