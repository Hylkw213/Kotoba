// Pairing with an always-on server by tapping its name (issue #166). The
// network side is in server_finder_test.dart.
import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/protocol/pair_uri.dart';
import 'package:kotoba_companion/protocol/server_finder.dart';
import 'package:kotoba_companion/screens/pair_screen.dart';
import 'package:kotoba_companion/screens/settings_screen.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/storage/stores.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'widget_test.dart' show FakeApi, makeDeps;

const _shelf = PairUri(id: 'srv', name: 'Shelf', fp: 'ab', code: 'c1');

class _FakeFinder extends ServerFinder {
  final _news = StreamController<void>.broadcast();
  List<PairUri> found = [];
  int starts = 0;
  int stops = 0;

  void show(List<PairUri> servers) {
    found = servers;
    _news.add(null);
  }

  @override
  List<PairUri> get servers => found;
  @override
  Stream<void> get changes => _news.stream;
  @override
  Future<void> start() async => starts++;
  @override
  Future<void> stop() async => stops++;
}

class _PairingApp extends AppState {
  _PairingApp(SharedPreferences prefs, {this.fails})
    : super(
        desktopStore: DesktopStore(prefs),
        credentialStore: MemoryCredentialStore(),
      );
  final Object? fails;
  final List<PairUri> paired = [];

  @override
  Future<void> pair(PairUri uri) async {
    paired.add(uri);
    if (fails != null) throw fails!;
  }
}

class _ServerApi extends FakeApi {
  int opened = 0;
  @override
  Future<void> letAnotherPhonePair() async => opened++;
}

Future<_PairingApp> _open(
  WidgetTester t,
  _FakeFinder finder, {
  DesktopRecord? paired,
  Object? fails,
}) async {
  final base = await makeDeps(ConnStatus.unpaired);
  final app = _PairingApp(await SharedPreferences.getInstance(), fails: fails)
    ..desktop = paired;
  t.view.physicalSize = const Size(1080, 2400);
  t.view.devicePixelRatio = 2.8125;
  addTearDown(t.view.reset);
  await t.pumpWidget(
    Deps(
      app: app,
      downloads: base.downloads,
      uploads: base.uploads,
      tracker: base.tracker,
      child: MaterialApp(home: PairScreen(finder: finder)),
    ),
  );
  return app;
}

void main() {
  testWidgets('a server shows up by itself and a tap pairs', (t) async {
    final finder = _FakeFinder();
    final app = await _open(t, finder);
    expect(find.text('Looking for one on this Wi-Fi…'), findsOneWidget);
    expect(finder.starts, 1);

    finder.show([_shelf]);
    await t.pumpAndSettle();
    await t.tap(find.text('Shelf'));
    await t.pumpAndSettle();
    expect(app.paired.single, same(_shelf));
    expect(finder.stops, 1); // its port is free for pairing
  });

  testWidgets('asks before a server replaces the computer', (t) async {
    final finder = _FakeFinder();
    final app = await _open(
      t,
      finder,
      paired: const DesktopRecord(id: 'd', name: 'Study PC', fp: 'cd'),
    );
    finder.show([_shelf]);
    await t.pumpAndSettle();
    await t.tap(find.byKey(const Key('server-srv')));
    await t.pumpAndSettle();
    expect(find.textContaining('takes the place of Study PC'), findsOneWidget);
    await t.tap(find.text('Cancel'));
    await t.pumpAndSettle();
    expect(app.paired, isEmpty);

    await t.tap(find.byKey(const Key('server-srv')));
    await t.pumpAndSettle();
    await t.tap(find.text('Pair').last);
    await t.pumpAndSettle();
    expect(app.paired, hasLength(1));
  });

  testWidgets('another phone was first: says so, and looks on', (t) async {
    final finder = _FakeFinder();
    await _open(t, finder, fails: ApiException(401, ''));
    finder.show([_shelf]);
    await t.pumpAndSettle();
    await t.tap(find.byKey(const Key('server-srv')));
    await t.pumpAndSettle();
    expect(
      find.textContaining('just paired with another phone'),
      findsOneWidget,
    );
    expect(finder.starts, 2);
  });

  testWidgets('Settings lets another phone pair, on a server only', (t) async {
    final base = await makeDeps(ConnStatus.connected);
    final api = _ServerApi();
    base.app.api = api;
    t.view.physicalSize = const Size(1080, 6000);
    t.view.devicePixelRatio = 2.8125;
    addTearDown(t.view.reset);
    Future<void> show() => t.pumpWidget(
      Deps(
        key: UniqueKey(),
        app: base.app,
        downloads: base.downloads,
        uploads: base.uploads,
        tracker: base.tracker,
        child: const MaterialApp(home: SettingsScreen()),
      ),
    );
    await show();
    expect(find.byKey(const Key('let-phone-pair')), findsNothing);

    base.app.onServer = true;
    await show();
    await t.tap(find.byKey(const Key('let-phone-pair')));
    await t.pumpAndSettle();
    expect(api.opened, 1);
    expect(find.textContaining('tap Study PC'), findsOneWidget);
  });
}
