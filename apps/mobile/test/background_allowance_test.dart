import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/platform.dart';
import 'package:kotoba_companion/theme/kotoba_theme.dart';
import 'package:kotoba_companion/screens/settings_screen.dart';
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
  test(
    'asks once per install when a download starts and not allowed',
    () async {
      final fake = FakeAllowance();
      final (dm, _) = await make(fake);
      await dm.startBook(doc);
      await pumpEventQueue();
      expect(fake.requests, 1);
      await dm.startBook(doc);
      await pumpEventQueue();
      expect(fake.requests, 1);
    },
  );

  test('does not ask when already allowed', () async {
    final fake = FakeAllowance()..allowed = true;
    final (dm, _) = await make(fake);
    await dm.startBook(doc);
    await pumpEventQueue();
    expect(fake.requests, 0);
  });

  testWidgets('settings row shows state and opens the request', (tester) async {
    final fake = FakeAllowance();
    final (dm, deps) = await make(fake);
    await tester.pumpWidget(
      MaterialApp(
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
    await tester.scrollUntilVisible(
      find.byKey(const Key('background-allowance')),
      200,
    );
    expect(
      find.textContaining("Tap so Android doesn't pause them"),
      findsOneWidget,
    );
    await tester.ensureVisible(find.byKey(const Key('background-allowance')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('background-allowance')));
    await tester.pumpAndSettle();
    expect(fake.requests, 1);
    fake.allowed = true;
    await dm.refreshBackgroundAllowed();
    await tester.pumpAndSettle();
    expect(find.text('Allowed'), findsOneWidget);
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
      tester.element(find.text('Paired computer')),
    ).style;
    expect(titleStyle.color, isNot(theme.colorScheme.onSurfaceVariant));
    await tester.scrollUntilVisible(find.text('Nothing yet'), 200);
    final subStyle = DefaultTextStyle.of(
      tester.element(find.text('Nothing yet')),
    ).style;
    expect(subStyle.color, theme.colorScheme.onSurfaceVariant);
  });
}
