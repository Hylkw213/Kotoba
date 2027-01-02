import 'dart:async';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/protocol/pair_uri.dart';
import 'package:kotoba_companion/screens/pair_screen.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/state/download_manager.dart';
import 'package:kotoba_companion/state/export_tracker.dart';
import 'package:kotoba_companion/state/upload_manager.dart';
import 'package:kotoba_companion/storage/stores.dart';
import 'package:kotoba_companion/widgets/qr_scanner.dart';
import 'package:shared_preferences/shared_preferences.dart';

/// Every pairing ends at once, with [answer].
class _App extends AppState {
  _App(SharedPreferences prefs)
    : super(
        desktopStore: DesktopStore(prefs),
        credentialStore: MemoryCredentialStore(),
      );
  final tried = <String>[];
  Exception answer = ApiException(401, 'expired');

  /// When set, pairing waits for it: the computer isn't there.
  Completer<void>? waiting;
  bool cancelled = false;
  @override
  Future<void> pair(PairUri uri) async {
    tried.add(uri.code);
    await waiting?.future;
    throw answer;
  }

  @override
  void cancelPairing() => cancelled = true;
}

String link(String code) =>
    'kotoba-pair:?v=2&id=d&name=Study%20PC&fp=${'0f' * 32}&code=$code';

Future<_App> _open(WidgetTester t) async {
  SharedPreferences.setMockInitialValues({});
  final prefs = await SharedPreferences.getInstance();
  final tmp = Directory.systemTemp.createTempSync('kotoba-scan');
  addTearDown(() => tmp.deleteSync(recursive: true));
  final app = _App(prefs);
  final dm = DownloadManager(prefs: prefs, baseDir: tmp, app: app);
  final tracker = ExportTracker(prefs: prefs, app: app, downloads: dm);
  addTearDown(tracker.dispose);
  await t.pumpWidget(
    Deps(
      app: app,
      downloads: dm,
      tracker: tracker,
      uploads: UploadManager(
        queue: UploadQueue(prefs),
        app: app,
        stagingDir: tmp,
      ),
      child: const MaterialApp(home: PairScreen()),
    ),
  );
  await t.tap(find.byKey(const Key('scan-code')));
  await t.pump();
  return app;
}

void main() {
  QrScanner scanner(WidgetTester t) => t.widget(find.byType(QrScanner));

  testWidgets('Cancel stops the camera too', (t) async {
    final app = await _open(t);
    app.answer = PairCancelled();
    scanner(t).onCode(link('one'));
    await t.pump();
    expect(find.byType(QrScanner), findsNothing);
    // The same code counts when scanning again.
    await t.tap(find.byKey(const Key('scan-code')));
    await t.pump();
    scanner(t).onCode(link('one'));
    await t.pump();
    expect(app.tried, ['one', 'one']);
    await t.pump(const Duration(seconds: 3));
  });

  testWidgets('leaving the page stops the attempt, as Cancel does', (t) async {
    final app = await _open(t);
    app.waiting = Completer();
    scanner(t).onCode(link('one'));
    await t.pump();
    expect(find.text('Cancel'), findsOneWidget);
    expect(app.cancelled, isFalse);
    await t.pumpWidget(const SizedBox());
    expect(app.cancelled, isTrue);
  });

  testWidgets('a refused code still in view is not tried again', (t) async {
    final app = await _open(t);
    for (var i = 0; i < 20; i++) {
      scanner(t).onCode(link('one'));
      await t.pump(const Duration(milliseconds: 300));
    }
    expect(app.tried, ['one']);
    expect(find.byKey(const Key('pair-error')), findsOneWidget);

    // Another code is: "Pair a new phone" was chosen again.
    scanner(t).onCode(link('two'));
    await t.pump();
    expect(app.tried, ['one', 'two']);

    // And the same one, once pointed at anew.
    await t.pump(const Duration(seconds: 3));
    scanner(t).onCode(link('two'));
    await t.pump();
    expect(app.tried, ['one', 'two', 'two']);
    await t.pump(const Duration(seconds: 3));
  });

  testWidgets('back from pasting, the scanner starts afresh', (t) async {
    await _open(t);
    scanner(t).onFailing(true);
    await t.pump();
    expect(find.byKey(const Key('toggle-paste')), findsNothing);
    await t.pump();
    await t.ensureVisible(find.text('Paste link instead'));
    await t.tap(find.text('Paste link instead'));
    await t.pump();
    await t.tap(find.byKey(const Key('toggle-paste')));
    await t.pump();
    expect(find.byKey(const Key('toggle-paste')), findsOneWidget);
  });
}
