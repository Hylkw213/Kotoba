import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/player/logic/stream_plan.dart'
    show StreamStatus, streamStatusMessage;
import 'package:kotoba_companion/player/mini_player.dart';
import 'package:kotoba_companion/player/player_controller.dart';
import 'package:kotoba_companion/player/player_host.dart';
import 'package:kotoba_companion/player/player_screen.dart';
import 'package:kotoba_companion/player/player_store.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'player_test.dart' show FakeBackend, download, openScreen;
import 'widget_test.dart' show makeDeps;

/// Never finishes loading: the book is still opening.
class _SlowBackend extends FakeBackend {
  final gate = Completer<void>();
  @override
  Future<Duration?> load(String path) async {
    await gate.future;
    return super.load(path);
  }
}

class _FailingBackend extends FakeBackend {
  @override
  Future<Duration?> load(String path) async => throw Exception('x');
}

Future<PlayerController> _controller(FakeBackend b) async {
  SharedPreferences.setMockInitialValues({});
  final store = PlayerStore(await SharedPreferences.getInstance());
  final c = PlayerController(
    download: download,
    backend: b,
    store: store,
    syncer: PositionSyncer(store: store, api: () => null),
  );
  addTearDown(c.close);
  return c;
}

void main() {
  testWidgets('mini player shows cover, title and play; tap opens the player', (
    t,
  ) async {
    SharedPreferences.setMockInitialValues({});
    final base = await makeDeps(ConnStatus.connected);
    final host = PlayerHost(
      app: base.app,
      store: PlayerStore(await SharedPreferences.getInstance()),
      backendFactory: FakeBackend.new,
    );
    addTearDown(host.close);
    await t.pumpWidget(
      Deps(
        app: base.app,
        downloads: base.downloads,
        uploads: base.uploads,
        tracker: base.tracker,
        player: host,
        child: const MaterialApp(
          home: Scaffold(bottomNavigationBar: MiniPlayer()),
        ),
      ),
    );
    expect(find.byKey(const Key('mini-player')), findsNothing);
    await host.open(download);
    await t.pump();
    await t.pump();
    // Opened but never played: no bar yet.
    expect(find.byKey(const Key('mini-player')), findsNothing);
    await host.current!.play();
    await host.current!.pause();
    await t.pump();
    await t.pump();
    // It has played: the bar stays, paused or not.
    expect(find.byKey(const Key('mini-cover')), findsOneWidget);
    expect(find.byKey(const Key('mini-title')), findsOneWidget);
    expect(find.text('Moby Dick'), findsOneWidget);
    expect(find.byKey(const Key('mini-play-pause')), findsOneWidget);
    expect(t.getSize(find.byKey(const Key('mini-play-pause'))).height, 48);
    expect(find.byType(PlayerScreen), findsNothing);

    // Docked flush: full width, 64dp (2dp progress line + 62dp row).
    final bar = t.getRect(find.byKey(const Key('mini-player')));
    expect(bar.width, t.view.physicalSize.width / t.view.devicePixelRatio);
    expect(bar.height, 64);
    final prog = t.widget<LinearProgressIndicator>(
      find.byKey(const Key('mini-progress')),
    );
    expect(prog.minHeight, 2);

    await t.tap(find.byKey(const Key('mini-title')), warnIfMissed: true);
    await t.pump();
    await t.pump(const Duration(milliseconds: 400));
    expect(find.byType(PlayerScreen), findsOneWidget);

    // System back collapses the full player.
    await t.binding.handlePopRoute();
    await t.pump();
    await t.pump(const Duration(milliseconds: 400));
    expect(find.byType(PlayerScreen), findsNothing);
    expect(find.byKey(const Key('mini-player')), findsOneWidget);
  });

  testWidgets('loading: cover/title at once, skeletons, busy play button', (
    t,
  ) async {
    final b = _SlowBackend();
    final c = await _controller(b);
    unawaited(c.init());
    await openScreen(t, c);
    expect(find.text('Moby Dick'), findsWidgets); // never blank
    expect(find.byKey(const Key('seek-skeleton')), findsOneWidget);
    expect(find.byKey(const Key('chapter-skeleton')), findsOneWidget);
    expect(find.byKey(const Key('seek')), findsNothing);
    final play = find.byKey(const Key('play-pause'));
    expect(
      find.descendant(
        of: play,
        matching: find.byType(CircularProgressIndicator),
      ),
      findsOneWidget,
    );
    expect(t.getSize(play), const Size(56, 56));
    b.gate.complete();
    await t.pump();
    await t.pump();
    expect(find.byKey(const Key('seek-skeleton')), findsNothing);
    expect(find.byKey(const Key('seek')), findsOneWidget);
  });

  testWidgets('error: Try again calls the retry path', (t) async {
    final c = await _controller(_FailingBackend());
    await c.init();
    var retried = 0;
    t.view.physicalSize = const Size(800, 1800);
    t.view.devicePixelRatio = 1;
    addTearDown(t.view.reset);
    await t.pumpWidget(
      MaterialApp(
        home: PlayerScreen(controller: c, onRetry: () => retried++),
      ),
    );
    await t.pump();
    expect(find.byKey(const Key('player-retry')), findsOneWidget);
    await t.tap(
      find.descendant(
        of: find.byKey(const Key('player-retry')),
        matching: find.byType(FilledButton),
      ),
    );
    expect(retried, 1);
  });

  testWidgets('connection lost shows a banner, playback controls stay', (
    t,
  ) async {
    final c = await _controller(FakeBackend());
    await c.init();
    c.streamStatus = StreamStatus.offline;
    await openScreen(t, c);
    expect(
      find.text(streamStatusMessage(StreamStatus.offline)!),
      findsOneWidget,
    );
    expect(find.byKey(const Key('play-pause')), findsOneWidget);
  });

  testWidgets('text scale 1.3 does not overflow', (t) async {
    final c = await _controller(FakeBackend());
    await c.init();
    t.view.physicalSize = const Size(1080, 2200);
    t.view.devicePixelRatio = 3;
    addTearDown(t.view.reset);
    await t.pumpWidget(
      MaterialApp(
        builder: (context, child) => MediaQuery(
          data: MediaQuery.of(
            context,
          ).copyWith(textScaler: const TextScaler.linear(1.3)),
          child: child!,
        ),
        home: PlayerScreen(controller: c),
      ),
    );
    await t.pump();
    expect(t.takeException(), isNull);
  });

  testWidgets('full player: one title, status bar icons contrast, chips fit', (
    t,
  ) async {
    final c = await _controller(FakeBackend());
    await c.init();
    t.view.physicalSize = const Size(360 * 3, 800 * 3);
    t.view.devicePixelRatio = 3;
    addTearDown(t.view.reset);
    await openScreen(t, c);
    expect(find.byKey(const Key('player-title')), findsNothing);
    expect(find.byKey(const Key('player-headline')), findsOneWidget);
    expect(find.byKey(const Key('more')), findsOneWidget);
    final region = t.widget<AnnotatedRegion<SystemUiOverlayStyle>>(
      find
          .descendant(
            of: find.byType(PlayerScreen),
            matching: find.byType(AnnotatedRegion<SystemUiOverlayStyle>),
          )
          .first,
    );
    expect(region.value.statusBarIconBrightness, Brightness.dark);
    expect(
      t.getSize(find.byKey(const Key('player-options'))).height,
      greaterThanOrEqualTo(44),
    );
    await t.tap(find.byKey(const Key('player-options')));
    await t.pump();
    for (final k in ['speed', 'sleep']) {
      expect(t.getSize(find.byKey(Key(k))).height, greaterThanOrEqualTo(48));
    }
  });
}
