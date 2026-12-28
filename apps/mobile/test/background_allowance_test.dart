import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/platform.dart';
import 'package:kotoba_companion/theme/kotoba_theme.dart';
import 'package:kotoba_companion/screens/computer_settings_screen.dart';
import 'package:kotoba_companion/screens/downloads_screen.dart';
import 'package:kotoba_companion/screens/settings_screen.dart';
import 'package:kotoba_companion/state/chunk_downloader.dart';
import 'package:kotoba_companion/storage/chunk_store.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/state/download_manager.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/storage/stores.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/state/export_tracker.dart';
import 'package:kotoba_companion/state/upload_manager.dart';

class FakeAllowance implements BackgroundAllowance {
  bool allowed = false;
  int requests = 0;
  @override
  Future<bool> isAllowed() async => allowed;
  @override
  Future<bool> request() async {
    requests++;
    return true;
  }
}

Future<(DownloadManager, Deps)> make(FakeAllowance fake) async {
  SharedPreferences.setMockInitialValues({});
  final prefs = await SharedPreferences.getInstance();
  final tmp = Directory.systemTemp.createTempSync('kotoba-bg');
  addTearDown(() => tmp.deleteSync(recursive: true));
  final app = AppState(
    desktopStore: DesktopStore(prefs),
    credentialStore: MemoryCredentialStore(),
  );
  app
    ..desktop = const DesktopRecord(id: 'd', name: 'Study PC', fp: 'ab')
    ..credentials = const Credentials('a', 'b');
  final dm = DownloadManager(
    prefs: prefs,
    baseDir: tmp,
    app: app,
    background: fake,
  );
  final tracker = ExportTracker(prefs: prefs, app: app, downloads: dm);
  addTearDown(tracker.dispose);
  final deps = Deps(
    app: app,
    downloads: dm,
    tracker: tracker,
    uploads: UploadManager(
      queue: UploadQueue(prefs),
      app: app,
      stagingDir: tmp,
    ),
    child: const SizedBox(),
  );
  return (dm, deps);
}

const doc = DocSummary(
  id: 'd1',
  title: 'Moby Dick',
  filename: 'm.pdf',
  format: 'pdf',
  status: 'ready',
  hasCover: false,
);

void main() {
  test('a download never opens the settings by itself', () async {
    final fake = FakeAllowance();
    final (dm, _) = await make(fake);
    await dm.startBook(doc);
    await pumpEventQueue();
    expect(fake.requests, 0);
    expect(dm.backgroundAllowed, isFalse);
  });

  testWidgets('Downloads says so while books come in, and opens the request', (
    tester,
  ) async {
    final fake = FakeAllowance();
    final (dm, deps) = await make(fake);
    await dm.refreshBackgroundAllowed();
    final dir = Directory.systemTemp.createTempSync('kotoba-allowance');
    addTearDown(() => dir.deleteSync(recursive: true));
    final book = BookDownloader(
      docId: 'd1',
      title: 'Moby Dick',
      store: ChunkStore(dir),
      api: () => null,
    )..status = BookDownloadStatus.transferring;
    addTearDown(book.dispose);
    dm.books['d1'] = book;
    await tester.pumpWidget(
      MaterialApp(
        home: Deps(
          app: deps.app,
          downloads: dm,
          tracker: deps.tracker,
          uploads: deps.uploads,
          child: const DownloadsScreen(),
        ),
      ),
    );
    await tester.pump();
    final hint = find.byKey(const Key('background-hint'));
    expect(hint, findsOneWidget);
    await tester.tap(
      find.descendant(of: hint, matching: find.byType(TextButton)),
    );
    await tester.pump();
    expect(fake.requests, 1);
    dm.books.clear();
    await tester.pumpWidget(const SizedBox());
  });

  testWidgets('settings subtitles use onSurfaceVariant, not the title colour', (
    tester,
  ) async {
    final fake = FakeAllowance();
    final (dm, deps) = await make(fake);
    final theme = kotobaTheme(Brightness.dark);
    await tester.pumpWidget(
      MaterialApp(
        theme: theme,
        home: Deps(
          app: deps.app,
          downloads: dm,
          tracker: deps.tracker,
          uploads: deps.uploads,
          child: const SettingsScreen(),
        ),
      ),
    );
    await tester.pumpAndSettle();
    final titleStyle = DefaultTextStyle.of(
      tester.element(find.text('Listening')),
    ).style;
    expect(titleStyle.color, isNot(theme.colorScheme.onSurfaceVariant));
    final subStyle = DefaultTextStyle.of(
      tester.element(
        find
            .descendant(
              of: find.byType(ComputerTile),
              matching: find.byType(Text),
            )
            .at(1),
      ),
    ).style;
    expect(subStyle.color, theme.colorScheme.onSurfaceVariant);
  });
}
