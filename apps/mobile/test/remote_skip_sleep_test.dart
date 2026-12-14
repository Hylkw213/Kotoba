import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/connect/connect_service.dart';
import 'package:kotoba_companion/connect/connect_ui.dart';
import 'package:kotoba_companion/player/player_host.dart';
import 'package:kotoba_companion/player/player_screen.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'connect_test.dart' show ConnApi, settle;
import 'player_test.dart' show FakeBackend, makeController;
import 'widget_test.dart' show makeDeps;

void main() {
  testWidgets('remote sheet and desktop bar use the configured skip '
      'intervals for icons and commands', (t) async {
    final base = await makeDeps(ConnStatus.connected);
    await base.app.desktopStore.saveSkipBackS(10);
    await base.app.desktopStore.saveSkipForwardS(45);
    final host = PlayerHost(
      app: base.app,
      store: PlayerStore(await SharedPreferences.getInstance()),
      backendFactory: FakeBackend.new,
    );
    addTearDown(host.close);
    final api = ConnApi();
    final svc = ConnectService(
      api: () => api,
      isConnected: () => true,
      player: host,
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
        player: host,
        connect: svc,
        child: MaterialApp(
          home: Scaffold(
            bottomNavigationBar: const DesktopBar(),
            body: Builder(
              builder: (c) => TextButton(
                key: const Key('open-remote'),
                onPressed: () => showRemoteSheet(c),
                child: const Text('open'),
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
    await t.pump();

    // The bar's forward button.
    await t.tap(find.byKey(const Key('desktop-skip')));
    expect(api.posted.last, {'action': 'skip', 'delta_ms': 45000});

    await t.tap(find.byKey(const Key('open-remote')));
    await t.pumpAndSettle();
    expect(find.byTooltip('Back 10 seconds'), findsOneWidget);
    expect(find.byTooltip('Forward 45 seconds'), findsWidgets);
    expect(find.byIcon(Icons.replay_10_rounded), findsOneWidget);
    expect(find.byIcon(Icons.forward_30_rounded), findsNothing);
    expect(find.byIcon(Icons.replay_30_rounded), findsNothing);

    await t.tap(find.byKey(const Key('remote-back')));
    expect(api.posted.last, {'action': 'skip', 'delta_ms': -10000});
    await t.tap(find.byKey(const Key('remote-forward')));
    expect(api.posted.last, {'action': 'skip', 'delta_ms': 45000});
  });

  testWidgets('sleep sheet offers the desktop presets and fits a small '
      'screen', (t) async {
    final c = await makeController(FakeBackend());
    t.view.physicalSize = const Size(360, 480);
    t.view.devicePixelRatio = 1;
    addTearDown(t.view.reset);
    await t.pumpWidget(MaterialApp(home: PlayerScreen(controller: c)));
    await t.pump();
    await t.tap(find.byKey(const Key('player-options')));
    await t.pump();
    await t.tap(find.byKey(const Key('sleep')));
    await t.pumpAndSettle();
    for (final m in [5, 10, 15, 30, 45, 60, 90]) {
      expect(find.byKey(Key('sleep-$m'), skipOffstage: false), findsOneWidget);
    }
    expect(
      find.byKey(const Key('sleep-eoc'), skipOffstage: false),
      findsOneWidget,
    );
    expect(t.takeException(), isNull);
    await t.scrollUntilVisible(
      find.byKey(const Key('sleep-90')),
      50,
      scrollable: find
          .descendant(
            of: find.byType(BottomSheet),
            matching: find.byType(Scrollable),
          )
          .first,
    );
    await t.tap(find.byKey(const Key('sleep-90')));
    await t.pumpAndSettle();
    expect(c.sleep.active, isTrue);
    c.cancelSleep();
  });
}
