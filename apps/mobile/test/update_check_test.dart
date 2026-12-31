import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/app_info.dart';
import 'package:kotoba_companion/logic/app_version.dart';
import 'package:kotoba_companion/state/home_tab.dart';
import 'package:kotoba_companion/screens/about_screen.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/state/update_checker.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'widget_test.dart' show makeDeps;

String release(String tag, {bool pre = false}) =>
    jsonEncode({'tag_name': tag, 'draft': false, 'prerelease': pre});

/// GitHub, the clock, and how often it was asked.
class FakeGitHub {
  int asked = 0;
  bool offline = false;
  int status = 200;
  String body = release('v9.0.0');
  DateTime now = DateTime(2027, 1, 1, 12);

  Future<(int, String)> fetch() async {
    asked++;
    if (offline) throw const SocketException('no network');
    return (status, body);
  }
}

Future<(UpdateChecker, FakeGitHub)> checker({
  Map<String, Object> saved = const {},
}) async {
  SharedPreferences.setMockInitialValues(saved);
  final gh = FakeGitHub();
  final u = UpdateChecker(
    prefs: await SharedPreferences.getInstance(),
    currentVersion: '0.3.0',
    fetch: gh.fetch,
    now: () => gh.now,
  );
  addTearDown(u.dispose);
  return (u, gh);
}

void main() {
  test('no update check in an app from the Play Store', () async {
    SharedPreferences.setMockInitialValues({});
    final prefs = await SharedPreferences.getInstance();
    expect(updateCheckerFor(prefs, null), isNotNull);
    expect(updateCheckerFor(prefs, true), isNull);
    // Android couldn't be asked this time: still from the Play Store.
    expect(updateCheckerFor(prefs, null), isNull);
    expect(updateCheckerFor(prefs, false), isNotNull);
    expect(updateCheckerFor(prefs, null), isNotNull);
  });

  group('versions', () {
    test('only plain versions are compared, by number', () {
      expect(parseVersion('v1.2.3'), [1, 2, 3]);
      for (final bad in ['latest-build', 'v1.0.0-rc.1', '1.0', '', null]) {
        expect(parseVersion(bad), isNull, reason: '$bad');
      }
      expect(isNewerVersion('0.10.0', '0.9.1'), isTrue);
      expect(isNewerVersion('0.9.1', '0.10.0'), isFalse);
      expect(isNewerVersion('0.3.0', '0.3.0'), isFalse);
      expect(isNewerVersion('latest-build', '0.3.0'), isFalse);
    });

    test('the note says which of the two is older', () {
      expect(versionNote(phone: '0.3.0', desktop: null), isNull);
      expect(versionNote(phone: '0.3.0', desktop: '0.3.0'), isNull);
      final older = versionNote(phone: '0.3.0', desktop: '0.2.9')!;
      expect(older.title, 'Kotoba on your computer is older');
      expect(older.text, contains('0.2.9'));
      final newer = versionNote(phone: '0.3.0', desktop: '0.4.0')!;
      expect(newer.title, 'Kotoba on this phone is older');
      expect(newer.text, contains('0.4.0'));
      // A desktop from before this doesn't say its version.
      expect(
        versionNote(phone: '0.3.0', desktop: '')!.title,
        'Kotoba on your computer is older',
      );
      expect(versionNote(phone: '0.2.0', desktop: ''), isNull);
    });
  });

  group('checking', () {
    testWidgets('option off (the default): never contacts the internet', (
      t,
    ) async {
      final (u, gh) = await checker();
      expect(u.weekly, isFalse);
      u.start();
      for (var day = 0; day < 30; day++) {
        gh.now = gh.now.add(const Duration(days: 1));
        await t.pump(const Duration(days: 1));
        u.didChangeAppLifecycleState(AppLifecycleState.paused);
        u.didChangeAppLifecycleState(AppLifecycleState.resumed);
        await t.pump(UpdateChecker.firstTick);
      }
      expect(gh.asked, 0);
    });

    testWidgets('weekly: at once, then not before a week has passed', (
      t,
    ) async {
      final (u, gh) = await checker();
      u.start();
      await u.setWeekly(true);
      await t.pump(const Duration(seconds: 1));
      expect(gh.asked, 1);
      expect(u.available, '9.0.0');
      gh.now = gh.now.add(const Duration(days: 6));
      await t.pump(UpdateChecker.tickEvery);
      expect(gh.asked, 1);
      gh.now = gh.now.add(const Duration(days: 1));
      await t.pump(UpdateChecker.tickEvery);
      expect(gh.asked, 2);
      // Off again: nothing more.
      await u.setWeekly(false);
      gh.now = gh.now.add(const Duration(days: 30));
      await t.pump(const Duration(days: 30));
      expect(gh.asked, 2);
    });

    testWidgets('a missed weekly check is tried again later, and only while '
        'the app is on screen', (t) async {
      final (u, gh) = await checker(saved: {'updates.weekly': true});
      gh.offline = true;
      u.start();
      await t.pump(UpdateChecker.firstTick);
      expect(gh.asked, 1);
      expect(u.checkedAt, isNull);
      // Opening the app again right away doesn't ask again.
      u.didChangeAppLifecycleState(AppLifecycleState.paused);
      u.didChangeAppLifecycleState(AppLifecycleState.resumed);
      await t.pump(UpdateChecker.firstTick);
      expect(gh.asked, 1);
      gh.offline = false;
      gh.now = gh.now.add(UpdateChecker.tickEvery);
      u.didChangeAppLifecycleState(AppLifecycleState.paused);
      await t.pump(const Duration(days: 1));
      expect(gh.asked, 1);
      u.didChangeAppLifecycleState(AppLifecycleState.resumed);
      await t.pump(UpdateChecker.firstTick);
      expect(gh.asked, 2);
      expect(u.available, '9.0.0');
    });

    testWidgets('a missed weekly check is tried again after two minutes, then '
        'less and less often', (t) async {
      final (u, gh) = await checker(saved: {'updates.weekly': true});
      Future<void> pass(Duration d) async {
        gh.now = gh.now.add(d);
        await t.pump(d);
      }

      gh.offline = true;
      u.start();
      await pass(UpdateChecker.firstTick);
      expect(gh.asked, 1);
      // Looked at again halfway: what is left of the two minutes stays.
      await pass(const Duration(seconds: 60));
      u.didChangeAppLifecycleState(AppLifecycleState.paused);
      u.didChangeAppLifecycleState(AppLifecycleState.resumed);
      await pass(UpdateChecker.firstTick);
      expect(gh.asked, 1);
      await pass(const Duration(seconds: 30));
      expect(gh.asked, 2);
      await pass(const Duration(minutes: 3));
      expect(gh.asked, 2);
      gh.offline = false;
      await pass(const Duration(minutes: 1));
      expect(gh.asked, 3);
      expect(u.available, '9.0.0');
      await pass(const Duration(days: 1));
      expect(gh.asked, 3);
    });

    testWidgets('one 5xx is asked again; too many requests are said', (
      t,
    ) async {
      final (u, gh) = await checker();
      gh.status = 502;
      final check = u.check();
      await t.pump();
      gh.status = 200;
      await t.pump(UpdateChecker.againAfter);
      await check;
      expect(gh.asked, 2);
      expect(u.available, '9.0.0');
      gh
        ..status = 403
        ..body = '{"message":"API rate limit exceeded"}';
      await expectLater(
        u.check(),
        throwsA(
          isA<UpdateCheckFailed>().having(
            (e) => e.message,
            'message',
            UpdateChecker.limited,
          ),
        ),
      );
    });

    test('pre-releases, odd tags and the same version are no update', () async {
      final (u, gh) = await checker();
      for (final body in [
        release('latest-build'),
        release('v9.0.0', pre: true),
        release('v0.3.0'),
        release('v0.2.9'),
      ]) {
        gh.body = body;
        await u.check();
        expect(u.available, isNull, reason: body);
        expect(u.checkedAt, gh.now);
      }
    });

    test('friendly errors, and a found version is kept', () async {
      final (u, gh) = await checker();
      await u.check();
      gh.offline = true;
      await expectLater(
        u.check(),
        throwsA(
          isA<UpdateCheckFailed>().having(
            (e) => e.message,
            'message',
            UpdateChecker.offline,
          ),
        ),
      );
      gh
        ..offline = false
        ..body = '<html>Sign in to the hotel Wi-Fi</html>';
      await expectLater(
        u.check(),
        throwsA(
          isA<UpdateCheckFailed>().having(
            (e) => e.message,
            'message',
            UpdateChecker.busy,
          ),
        ),
      );
      expect(u.available, '9.0.0');
    });
  });

  group('settings', () {
    Future<(Deps, FakeGitHub)> pumpApp(
      WidgetTester t, {
      Map<String, Object> saved = const {},
    }) async {
      t.view.physicalSize = const Size(1080, 2400);
      t.view.devicePixelRatio = 2.8125;
      addTearDown(t.view.reset);
      final d = await makeDeps(ConnStatus.searching);
      final (u, gh) = await checker(saved: saved);
      final deps = Deps(
        app: d.app,
        downloads: d.downloads,
        uploads: d.uploads,
        tracker: d.tracker,
        updates: u,
        child: const SizedBox(),
      );
      await t.pumpWidget(KotobaApp(deps: deps));
      await t.pump();
      return (deps, gh);
    }

    testWidgets('the button: offline message, then the new version', (t) async {
      final (_, gh) = await pumpApp(t);
      await t.tap(find.text('Settings').last);
      await t.pumpAndSettle();
      await t.tap(find.byKey(const Key('about')));
      await t.pumpAndSettle();
      expect(find.textContaining('You have Kotoba 0.3.0.'), findsOneWidget);
      gh.offline = true;
      await t.tap(find.byKey(const Key('update-check')));
      await t.pumpAndSettle();
      expect(find.textContaining("Couldn't reach GitHub"), findsOneWidget);
      gh.offline = false;
      await t.tap(find.byKey(const Key('update-check')));
      await t.pumpAndSettle();
      expect(find.textContaining("Couldn't reach GitHub"), findsNothing);
      expect(find.text('Kotoba 9.0.0 is available'), findsOneWidget);
      // Settings itself says so too.
      await t.pageBack();
      await t.pumpAndSettle();
      expect(find.text('Kotoba 9.0.0 is available'), findsOneWidget);
    });

    testWidgets('a missed weekly check shows nothing', (t) async {
      final (d, gh) = await pumpApp(t, saved: {'updates.weekly': true});
      gh.offline = true;
      d.updates!.start();
      await t.pump(UpdateChecker.firstTick);
      await t.pump();
      expect(gh.asked, 1);
      expect(find.byType(SnackBar), findsNothing);
      expect(
        t.widget<Badge>(find.byKey(const Key('settings-badge'))).isLabelVisible,
        isFalse,
      );
      homeTab.value = kSettingsTab;
      await t.pumpAndSettle();
      expect(find.textContaining("Couldn't reach GitHub"), findsNothing);
    });

    testWidgets('a found version puts a dot on Settings until it is opened', (
      t,
    ) async {
      final (d, _) = await pumpApp(t, saved: {'updates.weekly': true});
      bool dot() => t
          .widget<Badge>(find.byKey(const Key('settings-badge')))
          .isLabelVisible;
      d.updates!.start();
      await t.pump(UpdateChecker.firstTick);
      await t.pump();
      expect(dot(), isTrue);
      homeTab.value = kSettingsTab;
      await t.pumpAndSettle();
      homeTab.value = kLibraryTab;
      await t.pumpAndSettle();
      expect(dot(), isFalse);
    });

    testWidgets('the link is the release page', (t) async {
      final (u, _) = await checker(saved: {'updates.latest': '9.0.0'});
      final opened = <String>[];
      await t.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: UpdatesTiles(
              updates: u,
              open: (url) async {
                opened.add(url);
                return true;
              },
            ),
          ),
        ),
      );
      await t.tap(find.byKey(const Key('update-available')));
      expect(opened, [
        'https://github.com/Hylkw213/Kotoba/releases/tag/v9.0.0',
      ]);
    });

    testWidgets('the version note comes and goes with the computer\'s '
        'version', (t) async {
      final (d, _) = await pumpApp(t);
      homeTab.value = kSettingsTab;
      Future<void> desktopHas(String v) async {
        await d.app.desktopStore.saveDesktopVersion(v);
        d.app.bumpLibrary(); // any change of the app's state
        await t.pumpAndSettle();
      }

      await t.pumpAndSettle();
      expect(find.byKey(const Key('version-note')), findsNothing);
      await desktopHas('0.1.0');
      expect(find.text('Kotoba on your computer is older'), findsOneWidget);
      await desktopHas('99.0.0');
      expect(find.text('Kotoba on this phone is older'), findsOneWidget);
      await desktopHas(appVersion);
      expect(find.byKey(const Key('version-note')), findsNothing);
    });
  });
}
