import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:crypto/crypto.dart';
import 'package:flutter/material.dart' hide KeepAlive;
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/app_info.dart';
import 'package:kotoba_companion/logic/app_version.dart';
import 'package:kotoba_companion/platform.dart';
import 'package:kotoba_companion/state/home_tab.dart';
import 'package:kotoba_companion/screens/about_screen.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/state/update_checker.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'widget_test.dart' show makeDeps;

/// What the fake release's APK holds.
final apkBytes = List.generate(1000, (i) => i % 251);

String release(
  String tag, {
  bool pre = false,
  bool apk = true,
  String? digest,
}) => jsonEncode({
  'tag_name': tag,
  'draft': false,
  'prerelease': pre,
  'assets': [
    {'name': 'release.json', 'size': 5},
    if (apk)
      {
        'name': 'Kotoba-${tag.replaceFirst(RegExp('^(v|test-)'), '')}.apk',
        'size': apkBytes.length,
        'digest': digest ?? 'sha256:${sha256.convert(apkBytes)}',
      },
  ],
});

/// GitHub, the clock, and how often it was asked.
class FakeGitHub implements KeepAlive {
  int asked = 0;
  bool offline = false;
  int status = 200;
  String body = release('v9.0.0');

  /// The list of releases, asked for only with test builds on.
  int askedList = 0;
  String list = '[]';
  DateTime now = DateTime(2027, 1, 1, 12);

  /// The APK as it comes in, what was downloaded and given to the installer.
  Stream<List<int>> Function() apk = () =>
      Stream.fromIterable([apkBytes.sublist(0, 400), apkBytes.sublist(400)]);
  final downloaded = <Uri>[];
  final installed = <String>[];
  bool installer = true;
  late final Directory cache = Directory.systemTemp.createTempSync('update');

  Stream<List<int>> download(Uri url) {
    downloaded.add(url);
    return apk();
  }

  /// Asked Android to keep the app going, minus done with it.
  int kept = 0, begun = 0;
  @override
  Future<void> begin(String text) async => begun += ++kept;
  @override
  Future<void> update(String text) async {}
  @override
  Future<void> end() async => kept--;

  Future<bool> install(String path) async {
    installed.add(path);
    return installer;
  }

  Future<(int, String)> fetch(Uri url) async {
    final all = url == UpdateChecker.listUrl;
    all ? askedList++ : asked++;
    if (offline) throw const SocketException('no network');
    if (all) return (200, list);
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
    download: gh.download,
    cache: () async => gh.cache,
    openInstaller: gh.install,
    keepAlive: gh,
  );
  addTearDown(() {
    u.dispose();
    gh.cache.deleteSync(recursive: true);
  });
  return (u, gh);
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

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

    test('a test build comes before its release', () {
      const order = [
        '1.1.0',
        '1.1.1',
        '1.2.0-dev.9',
        '1.2.0-dev.13',
        '1.2.0',
        '1.3.0-dev.14',
      ];
      for (var i = 1; i < order.length; i++) {
        expect(isNewerVersion(order[i], order[i - 1]), isTrue);
        expect(isNewerVersion(order[i - 1], order[i]), isFalse);
      }
      expect(isNewerVersion('1.2.0-dev.9', '1.2.0-dev.9'), isFalse);
      expect(isNewerVersion('1.2.0-rc.1', '1.1.0'), isFalse);
      expect(versionNote(phone: '1.2.0-dev.9', desktop: '1.2.0-dev.9'), isNull);
      expect(
        versionNote(phone: '1.2.0-dev.9', desktop: '1.1.0')!.title,
        'Kotoba on your computer is older',
      );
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

    test('pre-releases, odd tags and the same version are no update', () async {
      final (u, gh) = await checker();
      for (final body in [
        release('latest-build'),
        release('v9.0.0', pre: true),
        release('v0.3.0'),
        release('v0.2.9'),
        release('v9.0.0', apk: false),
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

  group('test builds', () {
    String builds(List<String> tags) => '[${tags.join(',')}]';

    test('off: the list is never asked for', () async {
      final (u, gh) = await checker();
      gh.list = builds([release('test-9.1.0-dev.5', pre: true)]);
      await u.check();
      expect(u.available, '9.0.0');
      expect(gh.askedList, 0);
    });

    test('on: the newest one with an APK, unless a release is newer', () async {
      final (u, gh) = await checker(saved: {'updates.test_builds': true});
      gh.list = builds([
        release('test-9.1.0-dev.12', pre: true, apk: false),
        release('test-9.1.0-dev.9', pre: true),
        release('test-9.1.0-dev.10', pre: true),
        release('test-9.2.0-dev.1'), // not a pre-release
        release('v9.3.0', pre: true),
        release('latest-build', pre: true),
      ]);
      await u.check();
      expect(u.available, '9.1.0-dev.10');
      await u.install();
      expect(gh.downloaded, [
        Uri.parse(
          'https://github.com/Hylkw213/Kotoba/releases/download/test-9.1.0-dev.10/Kotoba-9.1.0-dev.10.apk',
        ),
      ]);
      gh.body = release('v9.1.0');
      await u.check();
      expect(u.available, '9.1.0');
      // Off again: a found test build is no longer offered.
      gh.body = release('v9.0.0');
      await u.check();
      expect(u.available, '9.1.0-dev.10');
      await u.setTestBuilds(false);
      expect(u.available, isNull);
    });

    test('an unusable list is an error, not "no newer version"', () async {
      final (u, gh) = await checker(saved: {'updates.test_builds': true});
      gh.list = '{"message": "rate limited"}';
      await expectLater(u.check(), throwsA(isA<UpdateCheckFailed>()));
      expect(u.checkedAt, isNull);
    });

    testWidgets('on: the weekly check is a daily one', (t) async {
      final (u, gh) = await checker(
        saved: {'updates.weekly': true, 'updates.test_builds': true},
      );
      u.start();
      await t.pump(UpdateChecker.firstTick);
      expect(gh.asked, 1);
      gh.now = gh.now.add(UpdateChecker.day);
      await t.pump(UpdateChecker.tickEvery);
      expect(gh.asked, 2);
    });
  });

  group('installing', () {
    Future<void> fails(UpdateChecker u, String message) => expectLater(
      u.install(),
      throwsA(
        isA<UpdateCheckFailed>().having((e) => e.message, 'message', message),
      ),
    );

    test('downloads the APK, checks it and opens the installer', () async {
      final (u, gh) = await checker();
      await u.check();
      expect(gh.downloaded, isEmpty); // only when asked
      final seen = <int>[];
      u.addListener(() {
        if (u.progress case final p?) seen.add(p.received);
      });
      final first = u.install();
      expect(u.installing, isTrue);
      await Future.wait([first, u.install()]);
      expect(gh.downloaded, [
        Uri.parse(
          'https://github.com/Hylkw213/Kotoba/releases/download/v9.0.0/Kotoba-9.0.0.apk',
        ),
      ]);
      expect(gh.installed, ['${gh.cache.path}/kotoba_update/Kotoba-9.0.0.apk']);
      expect(File(gh.installed.single).readAsBytesSync(), apkBytes);
      expect(seen, containsAllInOrder([0, 400, 1000]));
      expect(u.installing, isFalse);
      expect(u.progress, isNull);
      // Said no to Android, and tried again: not downloaded twice.
      await u.install();
      expect(gh.downloaded, hasLength(1));
      expect(gh.installed, hasLength(2));
    });

    test('takes the newest version, not the one found days ago', () async {
      final (u, gh) = await checker();
      await u.check();
      gh.body = release('v9.1.0');
      await u.install();
      expect(gh.installed.single, endsWith('Kotoba-9.1.0.apk'));
      gh.body = release('v0.3.0'); // taken back
      await fails(u, UpdateChecker.gone);
      expect(gh.installed, hasLength(1));
    });

    test('a broken download is never installed, and can be retried', () async {
      final (u, gh) = await checker();
      final good = gh.apk;
      for (final bad in <Stream<List<int>> Function()>[
        () => Stream.value(apkBytes.sublist(1)), // cut off
        () => Stream.value([...apkBytes, 0]), // too long
        () => Stream.value(List.filled(apkBytes.length, 7)), // other bytes
        () => Stream.error(const SocketException('gone')),
      ]) {
        gh.apk = bad;
        await fails(u, UpdateChecker.downloadFailed);
      }
      expect(gh.installed, isEmpty);
      expect((gh.begun, gh.kept), (4, 0));
      // Nothing left behind.
      expect(gh.cache.listSync(), isEmpty);
      gh.apk = good;
      gh.installer = false;
      await fails(u, UpdateChecker.noInstaller);
      gh.installer = true;
      await u.install();
      expect(gh.installed, hasLength(2));
    });

    test('done behind another app: the installer waits for Kotoba', () async {
      final (u, gh) = await checker();
      final binding = TestWidgetsFlutterBinding.instance;
      addTearDown(binding.resetInternalState);
      for (final s in [
        AppLifecycleState.inactive,
        AppLifecycleState.hidden,
        AppLifecycleState.paused,
      ]) {
        binding.handleAppLifecycleStateChanged(s);
      }
      final done = u.install();
      await Future<void>.delayed(const Duration(milliseconds: 200));
      expect(gh.downloaded, hasLength(1));
      expect(gh.installed, isEmpty);
      for (final s in [
        AppLifecycleState.hidden,
        AppLifecycleState.inactive,
        AppLifecycleState.resumed,
      ]) {
        binding.handleAppLifecycleStateChanged(s);
      }
      await done;
      expect(gh.installed, hasLength(1));
    });

    test('over a real connection: a redirect, and an error page', () async {
      final server = await HttpServer.bind('127.0.0.1', 0);
      addTearDown(() => server.close(force: true));
      server.listen((req) async {
        final res = req.response;
        if (req.uri.path == '/a') {
          await res.redirect(Uri.parse('/b'));
        } else {
          if (req.uri.path != '/b') res.statusCode = 404;
          res.add(apkBytes);
          await res.close();
        }
      });
      Future<List<int>> get(String path) => HttpOverrides.runWithHttpOverrides(
        () async => [
          await for (final b in downloadUpdate(
            Uri.parse('http://127.0.0.1:${server.port}$path'),
          ))
            ...b,
        ],
        _RealHttp(),
      );
      expect(await get('/a'), apkBytes);
      await expectLater(get('/gone'), throwsA(isA<HttpException>()));
    });

    testWidgets('the file goes once the update is installed', (t) async {
      final (u, gh) = await checker(saved: {'updates.latest': '0.3.0'});
      final file = File('${gh.cache.path}/kotoba_update/Kotoba-0.3.0.apk');
      await t.runAsync(() async {
        file.createSync(recursive: true);
        u.start();
        await Future<void>.delayed(const Duration(milliseconds: 100));
      });
      expect(file.existsSync(), isFalse);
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
      expect(find.text('Install Kotoba 9.0.0'), findsOneWidget);
      // Settings itself says so too.
      await t.pageBack();
      await t.pumpAndSettle();
      expect(find.text('Kotoba 9.0.0 is available'), findsOneWidget);
    });

    testWidgets('test builds: asks first, then checks at once', (t) async {
      final (d, gh) = await pumpApp(t);
      gh.list = '[${release('test-9.1.0-dev.5', pre: true)}]';
      homeTab.value = kSettingsTab;
      await t.pumpAndSettle();
      await t.tap(find.byKey(const Key('about')));
      await t.pumpAndSettle();
      final toggle = find.byKey(const Key('update-test-builds'));
      await t.tap(toggle);
      await t.pumpAndSettle();
      await t.tap(find.text('Cancel'));
      await t.pumpAndSettle();
      expect(d.updates!.testBuilds, isFalse);
      expect(gh.asked, 0);
      await t.tap(toggle);
      await t.pumpAndSettle();
      await t.tap(find.widgetWithText(FilledButton, 'Show test builds'));
      await t.pumpAndSettle();
      expect(find.text('Install Kotoba 9.1.0-dev.5'), findsOneWidget);
      expect(find.text('Check once a day'), findsOneWidget);
      // Off asks nothing, and takes the offer back.
      await t.tap(toggle);
      await t.pumpAndSettle();
      expect(find.textContaining('9.1.0-dev.5'), findsNothing);
      expect(gh.asked, 1);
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

    testWidgets('one row installs, the other opens the release page', (
      t,
    ) async {
      final (u, gh) = await checker(saved: {'updates.latest': '9.0.0'});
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
      gh.offline = true;
      await t.tap(find.byKey(const Key('update-available')));
      await t.pumpAndSettle();
      expect(find.text(UpdateChecker.offline), findsOneWidget);
      expect(opened, isEmpty);
      await t.tap(find.byKey(const Key('update-notes')));
      expect(opened, [
        'https://github.com/Hylkw213/Kotoba/releases/tag/v9.0.0',
      ]);
    });

    testWidgets(
      'the row shows how far the download is, also with big text on a '
      'small phone',
      (t) async {
        t.view.physicalSize = const Size(320, 640);
        t.view.devicePixelRatio = 1;
        t.platformDispatcher.textScaleFactorTestValue = 2;
        addTearDown(t.view.reset);
        addTearDown(t.platformDispatcher.clearAllTestValues);
        final (u, gh) = await checker(saved: {'updates.latest': '9.0.0'});
        final bytes = StreamController<List<int>>();
        gh.apk = () => bytes.stream;
        await t.pumpWidget(
          MaterialApp(
            home: Scaffold(
              body: SingleChildScrollView(child: UpdatesTiles(updates: u)),
            ),
          ),
        );
        Future<void> settle() async {
          for (var i = 0; i < 10; i++) {
            await t.runAsync(
              () => Future<void>.delayed(const Duration(milliseconds: 10)),
            );
            await t.pump();
          }
        }

        final row = find.byKey(const Key('update-available'));
        await t.tap(row);
        await settle();
        bytes.add(apkBytes.sublist(0, 500));
        await settle();
        expect(find.text('Downloading, 500 B of 1000 B'), findsOneWidget);
        expect(
          t
              .widget<LinearProgressIndicator>(
                find.byType(LinearProgressIndicator),
              )
              .value,
          0.5,
        );
        await t.tap(row); // no second download
        bytes.add(apkBytes.sublist(500));
        unawaited(bytes.close());
        await settle();
        expect(gh.downloaded, hasLength(1));
        expect(gh.installed, hasLength(1));
        expect(find.byType(LinearProgressIndicator), findsNothing);
        expect(t.takeException(), isNull);
      },
    );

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

/// The test binding answers every request with 400; this one lets them out.
class _RealHttp extends HttpOverrides {}
