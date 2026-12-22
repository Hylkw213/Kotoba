import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/connect/connect_service.dart';
import 'package:kotoba_companion/connect/connect_ui.dart';
import 'package:kotoba_companion/player/mini_player.dart';
import 'package:kotoba_companion/player/player_host.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'connect_test.dart' show ConnApi, settle;
import 'player_test.dart' show FakeBackend, download;
import 'widget_test.dart' show makeDeps;

void main() {
  testWidgets('desktop bar replaces the phone mini player while the desktop '
      'is active, paused or not', (t) async {
    SharedPreferences.setMockInitialValues({});
    final base = await makeDeps(ConnStatus.connected);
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
    host.onStartedPlaying = svc.phoneStartedPlaying;
    addTearDown(svc.dispose);
    await t.pumpWidget(
      Deps(
        app: base.app,
        downloads: base.downloads,
        uploads: base.uploads,
        tracker: base.tracker,
        player: host,
        connect: svc,
        child: const MaterialApp(
          home: Scaffold(
            bottomNavigationBar: Column(
              mainAxisSize: MainAxisSize.min,
              children: [DesktopBar(), MiniPlayer()],
            ),
          ),
        ),
      ),
    );
    svc.start();
    await t.runAsync(settle);
    await t.pump();
    await t.runAsync(() => host.open(download));
    host.current!.hasPlayed = true; // played earlier, paused now
    await t.pump();
    await t.pump();
    // Phone has a paused book, desktop nothing: mini player only.
    expect(find.byKey(const Key('mini-player')), findsOneWidget);
    expect(find.byKey(const Key('desktop-bar')), findsNothing);

    api.send('desktop_now_playing', {
      'doc_id': 'd1',
      'title': 'Moby',
      'playing': true,
    });
    await t.runAsync(settle);
    await t.pump();
    expect(find.byKey(const Key('desktop-bar')), findsOneWidget);
    expect(find.byKey(const Key('mini-player')), findsNothing);

    // Paused from the phone: the bar stays ("Paused on Studio").
    api.send('desktop_now_playing', {
      'doc_id': 'd1',
      'title': 'Moby',
      'playing': false,
    });
    await t.runAsync(settle);
    await t.pump();
    expect(find.byKey(const Key('desktop-bar')), findsOneWidget);
    expect(find.byKey(const Key('mini-player')), findsNothing);
    expect(find.textContaining('Paused on Studio'), findsOneWidget);

    // The phone starts playing: it becomes active again.
    await t.runAsync(() => host.current!.play());
    await t.pump();
    expect(find.byKey(const Key('desktop-bar')), findsNothing);
    expect(find.byKey(const Key('mini-player')), findsOneWidget);

    // Devices sheet: plain-word states, a check on the active device.
    await t.pumpWidget(const SizedBox());
  });

  testWidgets('devices and remote sheets: plain copy, check on the active '
      'device, Play here / Stop', (t) async {
    SharedPreferences.setMockInitialValues({});
    final base = await makeDeps(ConnStatus.connected);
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
            body: const Center(child: DevicesButton()),
            bottomNavigationBar: const DesktopBar(),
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
    });
    await t.runAsync(settle);
    await t.pump();
    await t.tap(find.byKey(const Key('devices-button')));
    await t.pumpAndSettle();
    expect(find.text('Tap to play here'), findsOneWidget);
    expect(find.text('Playing'), findsOneWidget);
    expect(find.byIcon(Icons.check_rounded), findsOneWidget);
    await t.tap(find.byKey(const Key('device-desktop')));
    await t.pumpAndSettle();

    await t.tap(find.byKey(const Key('desktop-title')));
    await t.pumpAndSettle();
    expect(find.byKey(const Key('remote-play-here')), findsOneWidget);
    // Default back interval is 15 s: the remote shows the same skip icon.
    expect(find.byTooltip('Back 15 seconds'), findsOneWidget);
    expect(find.byKey(const Key('remote-stop')), findsOneWidget);
    // The phone player's speed presets, and a Stop that names the computer.
    expect(find.byType(ChoiceChip), findsNWidgets(4));
    expect(find.byKey(const Key('remote-cover')), findsOneWidget);
    expect(find.textContaining('Stop on '), findsOneWidget);
    expect(
      t.widget<Text>(find.byKey(const Key('remote-speed'))).data,
      '1.0\u00d7',
    );
    await t.tap(find.byKey(const Key('remote-speed-up')));
    await t.pump();
    await t.tap(find.byKey(const Key('remote-speed-down')));
    await t.pump();
    final speeds = api.posted.where((c) => c['action'] == 'speed').toList();
    expect(speeds.map((c) => c['speed']), [1.1, 0.9]);
    api.send('desktop_now_playing', {
      'doc_id': 'd1',
      'title': 'Moby',
      'playing': true,
      'speed': 0.5,
    });
    await t.runAsync(settle);
    await t.pump();
    expect(
      t.widget<Text>(find.byKey(const Key('remote-speed'))).data,
      '0.5\u00d7',
    );
    expect(
      t
          .widget<IconButton>(find.byKey(const Key('remote-speed-down')))
          .onPressed,
      isNull,
    );
    await t.pumpWidget(const SizedBox());
  });
}
