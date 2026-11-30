import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/protocol/kotoba_api.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/state/download_manager.dart';
import 'package:kotoba_companion/state/export_tracker.dart';
import 'package:kotoba_companion/state/upload_manager.dart';
import 'package:kotoba_companion/storage/stores.dart';
import 'package:shared_preferences/shared_preferences.dart';

class FakeApi extends KotobaApi {
  FakeApi() : super();
  @override
  Future<List<RunningExport>> runningExports() async => const [];
  @override
  Future<List<DocSummary>> listDocs() async => const [
    DocSummary(
      id: 'd1',
      title: 'Moby Dick',
      filename: 'm.epub',
      format: 'epub',
      status: 'ready',
      hasCover: false,
    ),
    DocSummary(
      id: 'd2',
      title: 'Walden',
      filename: 'w.pdf',
      format: 'pdf',
      status: 'extracting',
      hasCover: false,
    ),
  ];
}

Future<Deps> makeDeps(ConnStatus status) async {
  SharedPreferences.setMockInitialValues({});
  final prefs = await SharedPreferences.getInstance();
  final tmp = Directory.systemTemp.createTempSync('kotoba-w');
  addTearDown(() => tmp.deleteSync(recursive: true));
  final app = AppState(
    desktopStore: DesktopStore(prefs),
    credentialStore: MemoryCredentialStore(),
  );
  app.desktop = const DesktopRecord(id: 'd', name: 'Study PC', fp: 'ab');
  app.credentials = const Credentials('a', 'b');
  app.status = status;
  if (status == ConnStatus.connected) app.api = FakeApi();
  final downloads = DownloadManager(prefs: prefs, baseDir: tmp, app: app);
  final tracker = ExportTracker(prefs: prefs, app: app, downloads: downloads);
  addTearDown(tracker.dispose);
  return Deps(
    app: app,
    downloads: downloads,
    tracker: tracker,
    uploads: UploadManager(
      queue: UploadQueue(prefs),
      app: app,
      stagingDir: tmp,
    ),
    child: const SizedBox(),
  );
}

void main() {
  testWidgets('library lists books and shows the connected banner', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(1080, 2400); // a phone, upright
    tester.view.devicePixelRatio = 2.8125;
    addTearDown(tester.view.reset);
    final deps = await makeDeps(ConnStatus.connected);
    await tester.pumpWidget(KotobaApp(deps: deps));
    await tester.pumpAndSettle();
    await tester.tap(
      find.descendant(
        of: find.byType(NavigationBar),
        matching: find.text('Library'),
      ),
    );
    await tester.pumpAndSettle();
    expect(find.text('Moby Dick'), findsOneWidget);
    expect(find.text('Walden'), findsOneWidget);
    // Connected: no full-width banner, just a small status in the app bar.
    expect(find.text('Connected to Study PC'), findsNothing);
    expect(find.byKey(const Key('connection-dot')), findsOneWidget);
    expect(find.text('Study PC'), findsOneWidget);
    expect(
      find.text('Not started'),
      findsOneWidget,
    ); // Moby Dick has no history
    expect(find.text('Preparing…'), findsOneWidget);
    expect(find.byTooltip('Send a book'), findsOneWidget);
  });

  testWidgets('searching shows no banner', (tester) async {
    final deps = await makeDeps(ConnStatus.searching);
    await tester.pumpWidget(KotobaApp(deps: deps));
    await tester.pump();
    expect(find.textContaining('Looking for'), findsNothing);
    expect(find.text('Retry'), findsNothing);
  });

  testWidgets('revoked banner offers re-pairing', (tester) async {
    final deps = await makeDeps(ConnStatus.revoked);
    await tester.pumpWidget(KotobaApp(deps: deps));
    await tester.pump();
    expect(find.textContaining('removed on your computer'), findsOneWidget);
    expect(find.text('Pair'), findsOneWidget);
  });
}
