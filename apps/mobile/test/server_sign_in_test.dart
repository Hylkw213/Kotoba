// The screens for an always-on server (#166). The network side is in
// server_finder_test.dart.
import 'dart:async';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/protocol/server_address.dart';
import 'package:kotoba_companion/protocol/server_finder.dart';
import 'package:kotoba_companion/screens/pair_screen.dart';
import 'package:kotoba_companion/screens/settings_screen.dart';
import 'package:kotoba_companion/screens/sign_in_screen.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/storage/stores.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'widget_test.dart' show makeDeps;

const _shelf = ServerInfo(
  id: 'srv',
  name: 'Shelf',
  fp: 'ab',
  address: ServerAddress('192.168.1.20'),
);

class _FakeFinder extends ServerFinder {
  final _news = StreamController<void>.broadcast();
  List<ServerInfo> found = [];

  void show(List<ServerInfo> servers) {
    found = servers;
    _news.add(null);
  }

  @override
  List<ServerInfo> get servers => found;
  @override
  Stream<void> get changes => _news.stream;
  @override
  Future<void> start() async {}
}

class _App extends AppState {
  _App(SharedPreferences prefs)
    : super(
        desktopStore: DesktopStore(prefs),
        credentialStore: MemoryCredentialStore(),
      );
  Object? fails;
  Completer<void>? slow;
  int cancelled = 0;
  final List<(ServerInfo, String)> tries = [];

  @override
  Future<void> signIn(ServerInfo server, String password) async {
    tries.add((server, password));
    if (fails != null) throw fails!;
    await slow?.future;
  }

  @override
  void cancelPairing() => cancelled++;
}

Future<_App> _open(WidgetTester t, Widget home, {DesktopRecord? paired}) async {
  final base = await makeDeps(ConnStatus.unpaired);
  final app = _App(await SharedPreferences.getInstance())..desktop = paired;
  t.view.physicalSize = const Size(1080, 2400);
  t.view.devicePixelRatio = 2.8125;
  addTearDown(t.view.reset);
  await t.pumpWidget(
    Deps(
      app: app,
      downloads: base.downloads,
      uploads: base.uploads,
      tracker: base.tracker,
      child: MaterialApp(home: home),
    ),
  );
  return app;
}

final _password = find.byKey(const Key('server-password'));
final _address = find.byKey(const Key('server-address'));
final _signIn = find.byKey(const Key('sign-in'));

void main() {
  testWidgets('a found server asks for its password', (t) async {
    final finder = _FakeFinder();
    final app = await _open(t, PairScreen(finder: finder));
    expect(find.text('Looking for one on this network…'), findsOneWidget);
    finder.show([_shelf]);
    await t.pumpAndSettle();
    await t.tap(find.text('Shelf (192.168.1.20)'));
    await t.pumpAndSettle();
    expect(_address, findsNothing);
    expect(find.byKey(const Key('replaces')), findsNothing);

    await t.tap(_signIn);
    await t.pumpAndSettle();
    expect(find.text("Enter the server's password."), findsOneWidget);
    expect(app.tries, isEmpty);

    app.fails = ApiException(401, '');
    await t.enterText(_password, 'nope');
    await t.tap(_signIn);
    await t.pumpAndSettle();
    expect(find.text('Wrong password.'), findsOneWidget);
    // Typing replaces it: the keyboard stays, all of it is selected.
    final field = t.widget<TextField>(_password);
    expect(field.focusNode!.hasFocus, isTrue);
    expect(field.controller!.selection.textInside('nope'), 'nope');

    app.fails = null;
    await t.enterText(_password, 'correct horse');
    await t.tap(_signIn);
    await t.pumpAndSettle();
    expect(app.tries.last, (_shelf, 'correct horse'));
    expect(find.byType(SignInScreen), findsNothing);
  });

  testWidgets("the code on a server's page leads to its password", (t) async {
    final asked = <String>[];
    await _open(
      t,
      PairScreen(
        finder: _FakeFinder(),
        ask: (a) async {
          asked.add('$a');
          if (asked.length == 1) throw const SocketException('');
          return _shelf;
        },
      ),
    );
    await t.ensureVisible(find.text('Paste link instead'));
    await t.tap(find.text('Paste link instead'));
    await t.pumpAndSettle();
    Future<void> enter() async {
      await t.enterText(
        find.byType(TextField),
        'kotoba-server://192.168.1.20:47800',
      );
      final pair = find.widgetWithText(FilledButton, 'Pair');
      await t.ensureVisible(pair);
      await t.tap(pair);
      await t.pumpAndSettle();
    }

    await enter();
    expect(find.textContaining("Can't reach the server at"), findsOneWidget);
    await enter();
    expect(asked, ['192.168.1.20', '192.168.1.20']);
    expect(_password, findsOneWidget);
    expect(_address, findsNothing);
  });

  testWidgets('going back while signing in cancels it', (t) async {
    final app = await _open(t, PairScreen(finder: _FakeFinder()));
    Future<void> open() async {
      await t.tap(find.byKey(const Key('enter-address')));
      await t.pumpAndSettle();
      await t.enterText(_address, '10.0.0.5');
      await t.enterText(_password, 'correct horse');
    }

    await open();
    await t.pageBack(); // nothing under way
    await t.pumpAndSettle();
    expect(app.cancelled, 0);

    app.slow = Completer();
    final nav = t.state<NavigatorState>(find.byType(Navigator));
    nav
        .push(
          MaterialPageRoute<bool>(
            builder: (_) => const SignInScreen(server: _shelf),
          ),
        )
        .ignore();
    await t.pumpAndSettle();
    await t.enterText(_password, 'correct horse');
    await t.tap(_signIn);
    await t.pump();
    await t.pageBack();
    await t.pumpAndSettle();
    expect(app.tries, hasLength(1));
    expect(app.cancelled, 1);
  });

  testWidgets('by address, with what can go wrong said plainly', (t) async {
    final asked = <String>[];
    Object? fails;
    final app = await _open(
      t,
      SignInScreen(
        ask: (a) async {
          asked.add('$a');
          if (fails != null) throw fails;
          return _shelf;
        },
      ),
      paired: const DesktopRecord(id: 'd', name: 'Study PC', fp: 'cd'),
    );
    expect(find.textContaining('takes the place of Study PC'), findsOneWidget);
    await t.enterText(_password, 'correct horse');
    Future<void> submit(String address) async {
      await t.enterText(_address, address);
      await t.tap(_signIn);
      await t.pumpAndSettle();
    }

    await submit('my server');
    expect(find.textContaining('Enter an address like'), findsOneWidget);
    fails = const SocketException('refused');
    await submit('10.0.0.5');
    expect(find.textContaining("Can't reach 10.0.0.5"), findsOneWidget);
    fails = const FormatException('');
    await submit('10.0.0.5:80');
    expect(find.textContaining('not a Kotoba server'), findsOneWidget);
    expect(app.tries, isEmpty);
    fails = null;
    await submit('10.0.0.5');
    expect(asked, ['10.0.0.5', '10.0.0.5:80', '10.0.0.5']);
    expect(app.tries.single, (_shelf, 'correct horse'));
  });

  testWidgets('Settings names the server and where it is', (t) async {
    final base = await makeDeps(ConnStatus.connected);
    base.app.desktop = const DesktopRecord(
      id: 'srv',
      name: 'Shelf',
      fp: 'ab',
      addresses: [ServerAddress('192.168.1.20')],
    );
    t.view.physicalSize = const Size(1080, 6000);
    t.view.devicePixelRatio = 2.8125;
    addTearDown(t.view.reset);
    await t.pumpWidget(
      Deps(
        app: base.app,
        downloads: base.downloads,
        uploads: base.uploads,
        tracker: base.tracker,
        child: const MaterialApp(home: SettingsScreen()),
      ),
    );
    expect(find.text('Shelf (192.168.1.20)'), findsOneWidget);
    await t.tap(find.text('Sign out'));
    await t.pumpAndSettle();
    expect(find.textContaining('need the password'), findsOneWidget);
  });
}
