import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/platform.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/state/download_manager.dart';
import 'package:kotoba_companion/state/export_tracker.dart';
import 'package:kotoba_companion/storage/stores.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'support/tls_server.dart';

// Plain `test`s (no widget binding), so real sockets work.

class RecNotifier implements Notifier {
  final shown = <String>[];
  @override
  Future<void> show(String title, String body) async => shown.add(body);
}

Future<void> waitFor(
  bool Function() cond, {
  Duration timeout = const Duration(seconds: 8),
}) async {
  final end = DateTime.now().add(timeout);
  while (!cond()) {
    if (DateTime.now().isAfter(end)) fail('condition not met within $timeout');
    await Future<void>.delayed(const Duration(milliseconds: 25));
  }
}

void main() {
  group('over the real transport', () {
    final hasSsl = opensslAvailable;
    late TestCert cert;
    late FakeDesktop desk;
    late SharedPreferences prefs;
    late AppState app;
    final creds = MemoryCredentialStore();

    setUp(() async {
      if (!hasSsl) return;
      SharedPreferences.setMockInitialValues({});
      prefs = await SharedPreferences.getInstance();
      cert = TestCert.generate();
      desk = await FakeDesktop.start(cert);
      app = AppState(
        desktopStore: DesktopStore(prefs),
        credentialStore: creds,
        ports: const [0],
        helloRetry: const Duration(milliseconds: 100),
        lostGrace: const Duration(milliseconds: 300),
        pairingWait: const Duration(seconds: 3),
      );
      app.desktop = DesktopRecord(
        id: 'desk-1',
        name: 'Test Desktop',
        fp: cert.fingerprint,
      );
      app.credentials = const Credentials('dev1', 'sekret');
      await creds.save(app.credentials!);
      await app.desktopStore.save(app.desktop!);
      await app.init();
      await waitFor(() => app.listenPort != null);
      await desk.keepDialing(app.listenPort!, n: 3);
      await waitFor(() => app.isConnected);
    });
    tearDown(() async {
      if (!hasSsl) return;
      await desk.stop();
      app.dispose();
      cert.dispose();
    });

    test(
      'timer-driven: running list -> done -> direct download of the real file',
      () async {
        final tmp = Directory.systemTemp.createTempSync('kotoba-trk-tls');
        addTearDown(() => tmp.deleteSync(recursive: true));
        final downloads = DownloadManager(prefs: prefs, baseDir: tmp, app: app);
        final notifier = RecNotifier();
        final tracker = ExportTracker(
          prefs: prefs,
          app: app,
          downloads: downloads,
          notifier: notifier,
          pollInterval: const Duration(milliseconds: 100),
          errorBackoff: const Duration(milliseconds: 100),
          handoffDelay: const Duration(milliseconds: 300),
        );
        addTearDown(tracker.dispose);
        final id = await app.api!.startExport('d1', 'm4b');
        expect(id, 'e1');
        tracker.add(
          TrackedExport(
            jobId: id,
            docId: 'd1',
            title: 'Moby Dick',
            format: 'm4b',
            startedAt: DateTime.now(),
          ),
        );
        desk.running.add({
          'job_id': 'e1',
          'doc_id': 'd1',
          'title': null,
          'format': null,
          'status': 'running',
          'progress': 50,
          'stage': 'encoding',
          'message': null,
        });
        await waitFor(() => tracker.byJob('e1')?.stage == 'encoding');
        expect(tracker.byJob('e1')!.fraction, closeTo(0.5, 1e-9));
        desk.running.clear();
        desk.jobs['e1'] = {
          'id': 'e1',
          'doc_id': 'd1',
          'status': 'done',
          'progress': 100,
        };
        await waitFor(() => tracker.byJob('e1') == null);
        expect(
          File(downloads.forExport('e1')!.path).readAsBytesSync(),
          desk.exportBytes,
        );
        expect(notifier.shown, ['Moby Dick is ready to play']);
        expect(
          desk.paths.where((p) => p == 'GET /api/exports/e1/download').length,
          1,
        );
      },
      skip: hasSsl ? false : opensslSkip,
    );

    test('a look that is never answered does not end the following', () async {
      final tmp = Directory.systemTemp.createTempSync('kotoba-trk-tls3');
      addTearDown(() => tmp.deleteSync(recursive: true));
      app.api!.answerWithin = const Duration(milliseconds: 300);
      desk
        ..runningHangs = 1
        ..jobs['e1'] = {
          'id': 'e1',
          'doc_id': 'd1',
          'status': 'running',
          'progress': 25,
        };
      final downloads = DownloadManager(prefs: prefs, baseDir: tmp, app: app);
      final tracker = ExportTracker(
        prefs: prefs,
        app: app,
        downloads: downloads,
        pollInterval: const Duration(milliseconds: 100),
        errorBackoff: const Duration(milliseconds: 100),
      );
      addTearDown(tracker.dispose);
      tracker.add(
        TrackedExport(
          jobId: 'e1',
          docId: 'd1',
          title: 'Moby Dick',
          format: 'm4b',
          startedAt: DateTime.now(),
        ),
      );
      await waitFor(() => tracker.byJob('e1')?.progress == 25);
      expect(desk.runningHangs, 0);
    }, skip: hasSsl ? false : opensslSkip);

    test(
      'older desktop (404 on /running) is followed through /api/jobs',
      () async {
        final tmp = Directory.systemTemp.createTempSync('kotoba-trk-tls2');
        addTearDown(() => tmp.deleteSync(recursive: true));
        desk.runningSupported = false;
        desk.jobs['e1'] = {
          'id': 'e1',
          'doc_id': 'd1',
          'status': 'running',
          'progress': 25,
        };
        final downloads = DownloadManager(prefs: prefs, baseDir: tmp, app: app);
        final tracker = ExportTracker(
          prefs: prefs,
          app: app,
          downloads: downloads,
          pollInterval: const Duration(milliseconds: 100),
          errorBackoff: const Duration(milliseconds: 100),
        );
        addTearDown(tracker.dispose);
        tracker.add(
          TrackedExport(
            jobId: 'e1',
            docId: 'd1',
            title: 'Moby Dick',
            format: 'm4b',
            startedAt: DateTime.now(),
          ),
        );
        await waitFor(() => tracker.byJob('e1')?.progress == 25);
        expect(tracker.legacy, isTrue);
        await tracker.cancel('e1');
        expect(desk.cancelled, ['e1']);
      },
      skip: hasSsl ? false : opensslSkip,
    );
  });
}
