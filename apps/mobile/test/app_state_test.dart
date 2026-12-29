import 'dart:async';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/platform.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/protocol/pair_uri.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/state/download_manager.dart';
import 'package:kotoba_companion/state/inbox_manager.dart';
import 'package:kotoba_companion/storage/stores.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'support/tls_server.dart';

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

class RecordingNotifier implements Notifier {
  final shown = <String>[];
  @override
  Future<void> show(String title, String body) async =>
      shown.add('$title|$body');
}

void main() {
  final hasSsl = opensslAvailable;
  late TestCert cert;
  late FakeDesktop desk;
  late SharedPreferences prefs;
  late MemoryCredentialStore creds;
  late AppState app;

  setUp(() async {
    if (!hasSsl) return;
    SharedPreferences.setMockInitialValues({});
    prefs = await SharedPreferences.getInstance();
    cert = TestCert.generate();
    desk = await FakeDesktop.start(cert);
    creds = MemoryCredentialStore();
    app = AppState(
      desktopStore: DesktopStore(prefs),
      credentialStore: creds,
      ports: const [0],
      helloRetry: const Duration(milliseconds: 100),
      lostGrace: const Duration(milliseconds: 300),
      pairingWait: const Duration(seconds: 3),
    );
  });
  tearDown(() async {
    if (!hasSsl) return;
    await desk.stop();
    app.dispose();
    cert.dispose();
  });

  PairUri uri({String? fp, String code = 'goodcode'}) => PairUri(
    id: 'desk-1',
    name: 'Test Desktop',
    fp: fp ?? cert.fingerprint,
    code: code,
  );

  Future<void> pairedAndConnected() async {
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
    await desk.keepDialing(app.listenPort!, n: 2);
  }

  group('pairing', () {
    Future<void> startPair(PairUri u) {
      final f = app.pair(u);
      f.catchError((_) {});
      return f;
    }

    test(
      'scan -> listen -> desktop dials -> POST pair -> saved + connected',
      () async {
        desk.appVersion = '1.2.3';
        final f = startPair(uri());
        await waitFor(() => app.listenPort != null);
        expect(app.status, ConnStatus.connecting);
        expect(await desk.dial(app.listenPort!), isTrue);
        await f;
        expect(app.status, ConnStatus.connected);
        expect(app.desktop!.name, 'Test Desktop');
        expect(app.desktopVersion, '1.2.3');
        expect(app.desktop!.fp, cert.fingerprint);
        expect((await creds.load())!.bearer, 'dev1.sekret');
        expect(app.isListening, isTrue); // normal mode: same pool, still open
        // and the pool now serves authenticated requests
        await desk.keepDialing(app.listenPort!, n: 1);
        expect((await app.api!.listDocs()).single.title, 'Moby Dick');
      },
      skip: hasSsl ? false : opensslSkip,
    );

    test(
      'a desktop with the wrong certificate never pairs (times out)',
      () async {
        final other = TestCert.generate();
        addTearDown(other.dispose);
        final f = startPair(uri(fp: other.fingerprint));
        await waitFor(() => app.listenPort != null);
        expect(await desk.dial(app.listenPort!), isFalse);
        await expectLater(f, throwsA(isA<TimeoutException>()));
        expect(app.status, ConnStatus.unpaired);
        expect(app.isPaired, isFalse);
      },
      skip: hasSsl ? false : opensslSkip,
    );

    test(
      'a refused code surfaces as ApiException and nothing is saved',
      () async {
        final f = startPair(uri(code: 'nope'));
        await waitFor(() => app.listenPort != null);
        await desk.dial(app.listenPort!);
        await expectLater(f, throwsA(isA<ApiException>()));
        expect(await creds.load(), isNull);
        expect(app.status, ConnStatus.unpaired);
      },
      skip: hasSsl ? false : opensslSkip,
    );

    test('cancelPairing aborts the wait', () async {
      final f = startPair(uri());
      await waitFor(() => app.listenPort != null);
      app.cancelPairing();
      await expectLater(f, throwsA(isA<PairCancelled>()));
      expect(app.status, ConnStatus.unpaired);
    }, skip: hasSsl ? false : opensslSkip);
  });

  group('connection', () {
    test(
      'desktop dials in -> hello -> connected; losing every socket -> searching',
      () async {
        await pairedAndConnected();
        await waitFor(() => app.isConnected);
        expect(desk.authHeaders, contains('Bearer dev1.sekret'));
        await desk.stop();
        // An idle pooled socket that died is only found out on use (the inbox
        // long-poll does this in the app): the failure flips the status.
        try {
          await app.api!.hello(timeout: const Duration(seconds: 2));
          fail('hello should fail');
        } catch (e) {
          app.noteTransportError(e);
        }
        await waitFor(() => app.status == ConnStatus.searching);
      },
      skip: hasSsl ? false : opensslSkip,
    );

    test(
      "the desktop's version is read on every hello, kept, and forgotten",
      () async {
        expect(app.desktopVersion, isNull);
        await pairedAndConnected();
        await waitFor(() => app.isConnected);
        expect(app.desktopVersion, ''); // an older one: it doesn't say
        desk.appVersion = '1.2.3';
        app.noteTransportError(const SocketException('gone'));
        expect(app.desktopVersion, '');
        await waitFor(() => app.isConnected && app.desktopVersion == '1.2.3');
        expect(DesktopStore(prefs).desktopVersion, '1.2.3');
        await app.forget();
        expect(app.desktopVersion, isNull);
      },
      skip: hasSsl ? false : opensslSkip,
    );

    test('a 401 on hello means revoked', () async {
      desk.validBearer = 'someone.else';
      await pairedAndConnected();
      await waitFor(() => app.status == ConnStatus.revoked);
      expect(app.isConnected, isFalse);
    }, skip: hasSsl ? false : opensslSkip);

    test('listens only while foreground or a transfer holds it', () async {
      await pairedAndConnected();
      await waitFor(() => app.isConnected);
      app.setForeground(false);
      await waitFor(
        () => !app.isListening && app.status == ConnStatus.searching,
      );
      final release = app.holdListening();
      await waitFor(() => app.isListening);
      release();
      await waitFor(() => !app.isListening);
      app.setForeground(true);
      await waitFor(() => app.isListening);
      await desk.keepDialing(app.listenPort!, n: 2);
      await waitFor(() => app.isConnected);
    }, skip: hasSsl ? false : opensslSkip);
  });

  group('inbox', () {
    test(
      'long-poll -> auto-download -> notification -> ack; duplicates are only acked',
      () async {
        final tmp = Directory.systemTemp.createTempSync('kotoba-inbox');
        addTearDown(() => tmp.deleteSync(recursive: true));
        final downloads = DownloadManager(prefs: prefs, baseDir: tmp, app: app);
        final notifier = RecordingNotifier();
        final inbox = InboxManager(
          app: app,
          downloads: downloads,
          notifier: notifier,
          wait: 1,
          retryDelay: const Duration(milliseconds: 100),
        );
        addTearDown(inbox.dispose);
        await pairedAndConnected();
        await waitFor(() => desk.inboxPolls >= 1);

        desk.inbox.add({
          'id': 'i1',
          'export_id': 'e1',
          'doc_id': 'd1',
          'title': 'Moby Dick',
          'format': 'm4b',
          'size_bytes': 100000,
          'queued_at': 'now',
        });
        await waitFor(() => desk.acked.contains('i1'));
        final d = downloads.forExport('e1')!;
        expect(File(d.path).readAsBytesSync(), desk.exportBytes);
        expect(notifier.shown, ['Kotoba|Moby Dick received from Test Desktop']);
        final downloadsSoFar = desk.paths
            .where((p) => p == 'GET /api/exports/e1/download')
            .length;
        expect(downloadsSoFar, 1);

        // The same export queued again: no second download, no second notification.
        desk.inbox.add({
          'id': 'i2',
          'export_id': 'e1',
          'doc_id': 'd1',
          'title': 'Moby Dick',
          'format': 'm4b',
          'size_bytes': 100000,
          'queued_at': 'now',
        });
        await waitFor(() => desk.acked.contains('i2'));
        expect(
          desk.paths.where((p) => p == 'GET /api/exports/e1/download').length,
          1,
        );
        expect(notifier.shown, hasLength(1));
      },
      skip: hasSsl ? false : opensslSkip,
    );

    test(
      'an item whose export was deleted on the computer (410) is acked, not retried (#241)',
      () async {
        final tmp = Directory.systemTemp.createTempSync('kotoba-inbox-gone');
        addTearDown(() => tmp.deleteSync(recursive: true));
        desk.downloadGone = true;
        final downloads = DownloadManager(prefs: prefs, baseDir: tmp, app: app);
        final notifier = RecordingNotifier();
        final inbox = InboxManager(
          app: app,
          downloads: downloads,
          notifier: notifier,
          wait: 1,
          retryDelay: const Duration(milliseconds: 100),
        );
        addTearDown(inbox.dispose);
        await pairedAndConnected();
        await waitFor(() => desk.inboxPolls >= 1);

        desk.inbox.add({
          'id': 'i1',
          'export_id': 'e1',
          'doc_id': 'd1',
          'title': 'Moby Dick',
          'format': 'm4b',
          'size_bytes': 100000,
          'queued_at': 'now',
        });
        await waitFor(() => desk.acked.contains('i1'));
        // Asked once, then let go: no retries, nothing kept, no notification.
        await Future<void>.delayed(const Duration(milliseconds: 400));
        expect(
          desk.paths.where((p) => p == 'GET /api/exports/e1/download').length,
          1,
        );
        expect(downloads.forExport('e1'), isNull);
        expect(downloads.active, isEmpty);
        expect(notifier.shown, isEmpty);
        expect(inbox.received, isEmpty);
      },
      skip: hasSsl ? false : opensslSkip,
    );

    test(
      'delivered is sent after download + timeline; retried after restart when it fails',
      () async {
        final tmp = Directory.systemTemp.createTempSync('kotoba-deliv');
        addTearDown(() => tmp.deleteSync(recursive: true));
        desk.timelineBody = '{"segments":[]}';
        desk.deliveredStatus = 503;
        final downloads = DownloadManager(prefs: prefs, baseDir: tmp, app: app);
        addTearDown(downloads.dispose);
        await pairedAndConnected();
        await waitFor(() => app.isConnected);
        const doc = DocSummary(
          id: 'd1',
          title: 'Moby Dick',
          filename: '',
          format: 'm4b',
          status: 'ready',
          hasCover: false,
        );
        const ex = ExportItem(
          jobId: 'e1',
          status: 'done',
          progress: 100,
          format: 'm4b',
        );
        await downloads.start(doc, ex);

        final tl = desk.paths.indexOf('GET /api/exports/e1/timeline');
        final dv = desk.paths.indexOf('POST /api/exports/e1/delivered');
        expect(tl, greaterThanOrEqualTo(0));
        expect(dv, greaterThan(tl)); // only after timeline handling
        expect(File(downloads.forExport('e1')!.path).existsSync(), isTrue);
        expect(prefs.getStringList('pending_delivered'), ['e1']);

        // "Restart": a fresh manager over the same prefs retries on connect.
        desk.deliveredStatus = 404; // export already gone counts as done
        final again = DownloadManager(prefs: prefs, baseDir: tmp, app: app);
        addTearDown(again.dispose);
        await waitFor(() => again.pendingDelivered.isEmpty);
        expect(prefs.getStringList('pending_delivered'), isEmpty);
      },
      skip: hasSsl ? false : opensslSkip,
    );

    const doc = DocSummary(
      id: 'd1',
      title: 'Moby Dick',
      filename: '',
      format: 'm4b',
      status: 'ready',
      hasCover: false,
    );
    const file = ExportItem(
      jobId: 'e1',
      status: 'done',
      progress: 100,
      format: 'm4b',
    );

    test(
      'a file that was whole when the app was closed is not sent again',
      () async {
        final tmp = Directory.systemTemp.createTempSync('kotoba-whole');
        addTearDown(() => tmp.deleteSync(recursive: true));
        await pairedAndConnected();
        await waitFor(() => app.isConnected);
        final here = File('${tmp.path}/downloads/e1/Moby Dick.m4b')
          ..createSync(recursive: true)
          ..writeAsBytesSync(desk.exportBytes);
        final downloads = DownloadManager(prefs: prefs, baseDir: tmp, app: app);
        addTearDown(downloads.dispose);
        await downloads.start(doc, file);
        expect(downloads.forExport('e1')!.path, here.path);
        expect(here.readAsBytesSync(), desk.exportBytes);
        expect(desk.exportBytesSent, 0);
      },
      skip: hasSsl ? false : opensslSkip,
    );

    test('a full phone stops a file at once, not at its end', () async {
      final tmp = Directory.systemTemp.createTempSync('kotoba-full');
      addTearDown(() => tmp.deleteSync(recursive: true));
      await pairedAndConnected();
      await waitFor(() => app.isConnected);
      desk.exportBytes = List.filled(5000000, 7);
      Directory('${tmp.path}/downloads/e1').createSync(recursive: true);
      // Every write to it fails: no space left on device.
      Link(
        '${tmp.path}/downloads/e1/Moby Dick.m4b.part',
      ).createSync('/dev/full');
      final downloads = DownloadManager(prefs: prefs, baseDir: tmp, app: app);
      addTearDown(downloads.dispose);
      var most = 0;
      downloads.addListener(() {
        final n = downloads.active['e1']?.done ?? 0;
        if (n > most) most = n;
      });
      await downloads.start(doc, file);
      expect(downloads.active['e1']!.error, contains('full'));
      expect(downloads.active['e1']!.done, 0);
      expect(most, 0);
    }, skip: hasSsl ? false : opensslSkip);

    test('410 Gone on download shows the removed-from-computer text', () async {
      final tmp = Directory.systemTemp.createTempSync('kotoba-gone');
      addTearDown(() => tmp.deleteSync(recursive: true));
      desk.downloadGone = true;
      final downloads = DownloadManager(prefs: prefs, baseDir: tmp, app: app);
      addTearDown(downloads.dispose);
      await pairedAndConnected();
      await waitFor(() => app.isConnected);
      const doc = DocSummary(
        id: 'd1',
        title: 'Moby Dick',
        filename: '',
        format: 'm4b',
        status: 'ready',
        hasCover: false,
      );
      await downloads.start(
        doc,
        const ExportItem(
          jobId: 'e1',
          status: 'done',
          progress: 100,
          format: 'm4b',
        ),
      );
      expect(
        downloads.active['e1']!.error,
        DownloadManager.removedFromComputerText,
      );
      expect(desk.paths, isNot(contains('POST /api/exports/e1/delivered')));
    }, skip: hasSsl ? false : opensslSkip);
  });
}
