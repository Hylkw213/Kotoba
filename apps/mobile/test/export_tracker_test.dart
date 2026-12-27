import 'dart:async';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kotoba_companion/app.dart';
import 'package:kotoba_companion/platform.dart';
import 'package:kotoba_companion/protocol/kotoba_api.dart';
import 'package:kotoba_companion/protocol/models.dart';
import 'package:kotoba_companion/state/app_state.dart';
import 'package:kotoba_companion/state/computer_library.dart';
import 'package:kotoba_companion/state/download_manager.dart';
import 'package:kotoba_companion/state/export_tracker.dart';
import 'package:kotoba_companion/state/inbox_manager.dart';
import 'package:kotoba_companion/state/upload_manager.dart';
import 'package:kotoba_companion/storage/stores.dart';
import 'package:shared_preferences/shared_preferences.dart';

class RecNotifier implements Notifier {
  final shown = <String>[];
  @override
  Future<void> show(String title, String body) async => shown.add(body);
}

/// Scriptable desktop API (no sockets).
class FakeApi extends KotobaApi {
  FakeApi() : super();
  bool runningSupported = true;
  List<RunningExport> running = [];
  final Map<String, JobInfo> jobs = {};
  final List<String> cancelled = [];
  final List<String> downloaded = [];
  int started = 0;

  /// The next download fails with this.
  Object? failNext;

  /// When set, downloads wait here (cancellable) after writing a `.part`.
  Completer<void>? hold;
  Object? runningError;
  int runningCalls = 0, jobCalls = 0;

  @override
  Future<List<RunningExport>> runningExports() async {
    runningCalls++;
    if (runningError != null) throw runningError!;
    if (!runningSupported) throw ApiException(404, 'nope');
    return running;
  }

  @override
  Future<JobInfo> getJob(String jobId) async {
    jobCalls++;
    final j = jobs[jobId];
    if (j == null) throw ApiException(404, 'none');
    return j;
  }

  @override
  Future<String> startExport(
    String docId,
    String format, {
    List<String>? chapterIds,
  }) async => 'new${++started}';

  @override
  Future<void> cancelExport(String jobId) async => cancelled.add(jobId);

  @override
  Future<File> download(
    String exportId,
    File dest, {
    ProgressCallback? onProgress,
    CancelToken? cancel,
    Duration stall = kStallTimeout,
  }) async {
    downloaded.add(exportId);
    final f = failNext;
    failNext = null;
    if (f != null) throw f;
    final h = hold;
    if (h != null) {
      await dest.parent.create(recursive: true);
      await File('${dest.path}.part').writeAsBytes([1]);
      final cancelled = Completer<void>();
      cancel?.listen(cancelled.complete);
      await Future.any([h.future, cancelled.future]);
      if (cancel?.isCancelled ?? false) throw TransferCancelled();
    }
    await Future<void>.delayed(const Duration(milliseconds: 20));
    await dest.parent.create(recursive: true);
    await dest.writeAsBytes([1, 2, 3]);
    return dest;
  }

  @override
  Future<String?> timelineJson(String exportId) async => null;
  @override
  Future<void> markDelivered(String exportId) async {
    delivered.add(exportId);
    await deliverHold?.future;
    if (goneThere.contains(exportId)) throw ApiException(404, 'none');
  }

  final delivered = <String>[];
  final goneThere = <String>{};
  Completer<void>? deliverHold;

  /// Holds back the cover, the last thing fetched with a file.
  Completer<void>? coverHold;
  @override
  Future<Uint8List?> cover(String docId) async {
    await coverHold?.future;
    return null;
  }

  @override
  Future<List<DocSummary>> listDocs() async {
    listed++;
    await listHold?.future;
    return [_doc];
  }

  int listed = 0;
  Completer<void>? listHold;
  @override
  Future<List<PhoneCollection>> listCollections() async => const [];
  @override
  Future<DesktopQueue> desktopQueue() async => const DesktopQueue();
  @override
  Future<List<ExportItem>> listExports(
    String docId, {
    bool partial = false,
  }) async => const [];
  @override
  Future<DocSummary> getDoc(String id) async => _doc;
}

const _doc = DocSummary(
  id: 'd1',
  title: 'Moby Dick',
  filename: 'm.epub',
  format: 'epub',
  status: 'ready',
  hasCover: false,
);

JobInfo job(String id, String status, {double p = 0, String? msg}) =>
    JobInfo(id: id, docId: 'd1', status: status, progress: p, message: msg);

RunningExport run(
  String id, {
  double p = 10,
  String status = 'running',
  String? stage,
}) => RunningExport(
  jobId: id,
  docId: 'd1',
  title: 'Moby Dick',
  format: 'm4b',
  status: status,
  progress: p,
  stage: stage,
);

class Rig {
  late SharedPreferences prefs;
  late Directory tmp;
  late AppState app;
  late FakeApi api;
  late DownloadManager downloads;
  late ExportTracker tracker;
  final notifier = RecNotifier();
  DateTime clock = DateTime(2026, 11, 13, 12);

  static Future<Rig> make({Map<String, Object> initial = const {}}) async {
    final r = Rig();
    SharedPreferences.setMockInitialValues(initial);
    r.prefs = await SharedPreferences.getInstance();
    r.tmp = Directory.systemTemp.createTempSync('kotoba-trk');
    addTearDown(() => r.tmp.deleteSync(recursive: true));
    r.app = AppState(
      desktopStore: DesktopStore(r.prefs),
      credentialStore: MemoryCredentialStore(),
    );
    r.app.desktop = const DesktopRecord(id: 'd', name: 'PC', fp: 'ab');
    r.app.credentials = const Credentials('a', 'b');
    r.app.status = ConnStatus.connected;
    r.api = FakeApi();
    r.app.api = r.api;
    r.downloads = DownloadManager(prefs: r.prefs, baseDir: r.tmp, app: r.app);
    r.tracker = r.newTracker();
    return r;
  }

  ExportTracker newTracker() {
    final t = ExportTracker(
      prefs: prefs,
      app: app,
      downloads: downloads,
      notifier: notifier,
      pollInterval: const Duration(hours: 1), // tests drive tick() themselves
      errorBackoff: const Duration(hours: 1),
      handoffDelay: const Duration(seconds: 20),
      now: () => clock,
    );
    addTearDown(t.dispose);
    return t;
  }

  TrackedExport add(String id) {
    final e = TrackedExport(
      jobId: id,
      docId: 'd1',
      title: 'Moby Dick',
      format: 'm4b',
      startedAt: clock,
    );
    tracker.add(e);
    return e;
  }
}

void main() {
  group('persistence', () {
    test('rows survive a restart', () async {
      final r = await Rig.make();
      r.add('j1');
      r.api.running = [run('j1', p: 42, stage: 'synthesizing')];
      await r.tracker.tick();
      await Future<void>.delayed(Duration.zero);
      final again = r.newTracker();
      final row = again.byJob('j1')!;
      expect(row.title, 'Moby Dick');
      expect(row.progress, 42);
      expect(row.stage, 'synthesizing');
      expect(row.format, 'm4b');
    });
  });

  group('polling', () {
    test(
      'running -> progress -> done -> grace -> direct download -> removed + notification',
      () async {
        final r = await Rig.make();
        r.add('j1');
        r.api.running = [run('j1', p: 30)];
        await r.tracker.tick();
        expect(r.tracker.byJob('j1')!.fraction, closeTo(0.3, 1e-9));
        expect(r.tracker.hasRunning, isTrue);

        // Gone from the running list and the job says done.
        r.api.running = [];
        r.api.jobs['j1'] = job('j1', 'done', p: 100);
        await r.tracker.tick();
        expect(r.tracker.byJob('j1')!.isDone, isTrue);
        expect(r.api.downloaded, isEmpty); // inbox gets its grace period

        r.clock = r.clock.add(const Duration(seconds: 10));
        await r.tracker.tick();
        expect(r.api.downloaded, isEmpty);

        r.clock = r.clock.add(const Duration(seconds: 15));
        await r.tracker.tick();
        await waitFor(() => r.tracker.byJob('j1') == null);
        expect(r.api.downloaded, ['j1']);
        expect(r.downloads.forExport('j1'), isNotNull);
        expect(r.notifier.shown, ['Moby Dick is ready to play']);
        // Further rounds never download again.
        await r.tracker.tick();
        expect(r.api.downloaded, ['j1']);
      },
    );

    test(
      'inbox delivery inside the grace period: no direct download, one notification',
      () async {
        final r = await Rig.make();
        final inboxNotifier = RecNotifier();
        final inbox = InboxManager(
          app: r.app,
          downloads: r.downloads,
          notifier: inboxNotifier,
          tracker: r.tracker,
          wait: 0,
        );
        addTearDown(inbox.dispose);
        r.add('j1');
        r.api.jobs['j1'] = job('j1', 'done', p: 100);
        await r.tracker.tick();
        expect(r.tracker.byJob('j1')!.isDone, isTrue);

        // The inbox loop delivers (simulated through the same download path).
        await r.downloads.start(
          _doc,
          const ExportItem(
            jobId: 'j1',
            status: 'done',
            progress: 100,
            format: 'm4b',
          ),
        );
        expect(r.tracker.byJob('j1'), isNull);
        r.clock = r.clock.add(const Duration(minutes: 5));
        await r.tracker.tick();
        expect(r.api.downloaded, ['j1']); // exactly once
        expect(r.notifier.shown, ['Moby Dick is ready to play']);
      },
    );

    test(
      'a failed file download says what to do and Retry finishes it',
      () async {
        final r = await Rig.make();
        r.api.failNext = const SocketException('reset');
        r.downloads.fileWait = const Duration(milliseconds: 20);
        const item = ExportItem(
          jobId: 'j1',
          status: 'done',
          progress: 100,
          format: 'm4b',
        );
        await r.downloads.start(_doc, item);
        final a = r.downloads.active['j1']!;
        expect(a.status, ActiveStatus.failed);
        expect(a.error, DownloadManager.downloadStoppedText);
        expect(a.errorDetails, contains('reset'));
        await r.downloads.retry('j1');
        expect(r.downloads.active, isEmpty);
        expect(r.downloads.forExport('j1'), isNotNull);
      },
    );

    test(
      'a file download goes on by itself once the computer is back',
      () async {
        final r = await Rig.make();
        r.api.failNext = const SocketException('reset');
        const item = ExportItem(
          jobId: 'j1',
          status: 'done',
          progress: 100,
          format: 'm4b',
        );
        final done = r.downloads.start(_doc, item);
        await waitFor(() => r.app.status == ConnStatus.searching);
        expect(r.downloads.active['j1']!.status, ActiveStatus.running);
        r.app.status = ConnStatus.connected;
        r.app.bumpLibrary(); // tells its listeners
        await done;
        expect(r.downloads.forExport('j1'), isNotNull);
        expect(r.api.downloaded, ['j1', 'j1']);
      },
    );

    test('cancelling the transfer of a finished export drops it for good and '
        'deletes the partial file', () async {
      final r = await Rig.make();
      r.add('j1');
      r.api.jobs['j1'] = job('j1', 'done', p: 100);
      await r.tracker.tick();
      r.clock = r.clock.add(const Duration(minutes: 1));
      r.api.hold = Completer<void>();
      await r.tracker.tick();
      await waitFor(() => r.downloads.active.containsKey('j1'));
      final dir = Directory('${r.tmp.path}/downloads/j1');
      await waitFor(() => dir.existsSync());
      r.tracker.cancelDownload('j1');
      await waitFor(() => r.downloads.active.isEmpty);
      await waitFor(() => !dir.existsSync());
      expect(r.tracker.byJob('j1'), isNull);
      // A "restart" does not download it again.
      final again = r.newTracker();
      r.api.hold = null;
      await again.tick();
      expect(again.byJob('j1'), isNull);
      expect(r.api.downloaded, ['j1']);
    });

    test('a download already running (inbox) blocks the direct one', () async {
      final r = await Rig.make();
      r.add('j1');
      r.api.jobs['j1'] = job('j1', 'done', p: 100);
      await r.tracker.tick();
      r.clock = r.clock.add(const Duration(minutes: 1));
      final inboxStart = r.downloads.start(
        _doc,
        const ExportItem(
          jobId: 'j1',
          status: 'done',
          progress: 100,
          format: 'm4b',
        ),
      );
      await r.tracker.tick();
      await inboxStart;
      await waitFor(() => r.tracker.byJob('j1') == null);
      expect(r.api.downloaded, ['j1']);
    });

    test(
      'failed keeps the message; retry re-POSTs and replaces the row; dismiss removes',
      () async {
        final r = await Rig.make();
        r.add('j1');
        r.api.jobs['j1'] = job('j1', 'failed', msg: 'could not reach engine');
        await r.tracker.tick();
        final row = r.tracker.byJob('j1')!;
        expect(row.isFailed, isTrue);
        expect(row.message, 'could not reach engine');
        expect(r.tracker.hasRunning, isFalse);

        expect(await r.tracker.retry('j1'), isTrue);
        expect(r.tracker.byJob('j1'), isNull);
        expect(r.tracker.byJob('new1')!.isRunning, isTrue);
        r.tracker.dismiss('new1');
        expect(r.tracker.exports, isEmpty);
      },
    );

    test(
      'cancelled by the desktop drops the row; cancel() POSTs and drops',
      () async {
        final r = await Rig.make();
        r.add('j1');
        r.add('j2');
        r.api.jobs['j1'] = job('j1', 'cancelled');
        r.api.jobs['j2'] = job('j2', 'running', p: 5);
        await r.tracker.tick();
        expect(r.tracker.byJob('j1'), isNull);
        await r.tracker.cancel('j2');
        expect(r.api.cancelled, ['j2']);
        expect(r.tracker.exports, isEmpty);
      },
    );

    test(
      '404 on /running falls back to /api/jobs/{id} and is remembered',
      () async {
        final r = await Rig.make();
        r.api.runningSupported = false;
        r.add('j1');
        r.api.jobs['j1'] = job('j1', 'running', p: 60, msg: 'Encoding');
        await r.tracker.tick();
        expect(r.tracker.legacy, isTrue);
        expect(r.tracker.byJob('j1')!.fraction, closeTo(0.6, 1e-9));
        final calls = r.api.runningCalls;
        await r.tracker.tick();
        expect(r.api.runningCalls, calls); // not asked again
        r.api.jobs['j1'] = job('j1', 'done', p: 100);
        await r.tracker.tick();
        expect(r.tracker.byJob('j1')!.isDone, isTrue);
      },
    );

    test(
      'desktop-known running jobs are merged in; null title keeps the local one',
      () async {
        final r = await Rig.make();
        r.add('j1');
        r.api.running = [
          const RunningExport(
            jobId: 'j1',
            docId: 'd1',
            status: 'running',
            progress: 20,
          ),
          run('j9', p: 5),
        ];
        await r.tracker.tick();
        expect(r.tracker.byJob('j1')!.title, 'Moby Dick');
        expect(r.tracker.byJob('j9'), isNotNull);
      },
    );

    test(
      'errors back off without losing rows; a job the desktop forgot is dropped',
      () async {
        final r = await Rig.make();
        r.add('j1');
        r.api.runningError = ApiException(500, 'boom');
        await r.tracker.tick();
        expect(r.tracker.byJob('j1')!.isRunning, isTrue);
        r.api.runningError = null;
        await r.tracker.tick(); // not in list, getJob 404 -> forgotten
        expect(r.tracker.byJob('j1'), isNull);
      },
    );

    test('no polling while disconnected', () async {
      final r = await Rig.make();
      r.add('j1');
      r.app.status = ConnStatus.searching;
      await r.tracker.tick();
      expect(r.api.runningCalls, 0);
    });
  });

  group('a file', () {
    const item = ExportItem(
      jobId: 'x1',
      status: 'done',
      progress: 100,
      format: 'm4b',
    );
    Future<void> until(bool Function() ok) async {
      for (var i = 0; i < 200 && !ok(); i++) {
        await Future<void>.delayed(const Duration(milliseconds: 5));
      }
      expect(ok(), isTrue);
    }

    test('of a book removed meanwhile does not come back', () async {
      final r = await Rig.make();
      r.api.coverHold = Completer<void>();
      final done = r.downloads.start(_doc, item);
      final folder = Directory('${r.tmp.path}/downloads/x1');
      await until(() => folder.existsSync());
      await Future<void>.delayed(const Duration(milliseconds: 60));
      await r.downloads.removeFromPhone('d1');
      r.api.coverHold!.complete();
      await done;
      expect(r.downloads.downloads, isEmpty);
      expect(r.downloads.active, isEmpty);
      expect(folder.existsSync(), isFalse);
    });

    test(
      'the library is read again after a change while it was being read',
      () async {
        final r = await Rig.make();
        r.api.listHold = Completer<void>();
        final library = ComputerLibrary(app: r.app, downloads: r.downloads);
        addTearDown(library.dispose);
        await until(() => r.api.listed == 1);
        r.app.bumpLibrary(); // "Mark as finished", say
        r.app.bumpLibrary();
        await Future<void>.delayed(Duration.zero);
        r.api.listHold!.complete();
        await until(() => r.api.listed == 2);
        await Future<void>.delayed(const Duration(milliseconds: 30));
        expect(r.api.listed, 2);
      },
    );

    test('of a book with a very long title is saved', () async {
      final r = await Rig.make();
      await r.downloads.start(
        DocSummary(
          id: 'd1',
          title: 'On the origin of species ' * 12,
          filename: 'o.pdf',
          format: 'pdf',
          status: 'ready',
          hasCover: false,
        ),
        item,
      );
      expect(r.downloads.downloads, hasLength(1));
      expect(r.downloads.downloads.single.path, endsWith('.m4b'));
    });

    test('is reported once: also one that came in meanwhile, and one the '
        'computer no longer has', () async {
      final r = await Rig.make();
      r.api.deliverHold = Completer<void>();
      r.downloads.pendingDelivered.add('old');
      r.api.goneThere.add('old');
      final first = r.downloads.flushDelivered();
      r.downloads.pendingDelivered.add('later');
      await r.downloads.flushDelivered();
      r.api.deliverHold!.complete();
      await first;
      expect(r.api.delivered, ['old', 'later']);
      expect(r.downloads.pendingDelivered, isEmpty);
    });
  });

  test('RunningExport parses the {"exports": [...]} shape', () {
    final x = RunningExport.fromJson({
      'job_id': 'j',
      'doc_id': 'd',
      'title': null,
      'format': null,
      'status': 'running',
      'progress': 55,
      'stage': null,
      'message': null,
    });
    expect(x.title, isNull);
    expect(progressToFraction(x.progress), closeTo(0.55, 1e-9));
  });

  group('screens', () {
    Future<(Rig, Deps)> pump(WidgetTester t) async {
      final r = await Rig.make();
      final deps = Deps(
        app: r.app,
        downloads: r.downloads,
        tracker: r.tracker,
        uploads: UploadManager(
          queue: UploadQueue(r.prefs),
          app: r.app,
          stagingDir: r.tmp,
        ),
        child: const SizedBox(),
      );
      return (r, deps);
    }

    testWidgets('the Library card follows a file being made, and its menu '
        'stops, retries or forgets it (#344)', (t) async {
      t.view.physicalSize = const Size(800, 2000);
      t.view.devicePixelRatio = 1;
      addTearDown(t.view.reset);
      final (r, deps) = await pump(t);
      await t.runAsync(
        () => r.downloads.library.add(
          const DocSummary(
            id: 'd1',
            title: 'Moby Dick',
            filename: 'moby.epub',
            format: 'epub',
            status: 'ready',
            hasCover: false,
          ),
        ),
      );
      await t.pumpWidget(KotobaApp(deps: deps));
      await t.pumpAndSettle();
      expect(find.byKey(const Key('downloads-badge')), findsOneWidget);

      r.add('j1');
      r.tracker.exports.first
        ..status = 'running'
        ..progress = 42
        ..stage = 'synthesizing';
      r.tracker.add(r.tracker.exports.first); // notify
      await t.pump();
      expect(find.text('Making a file on computer 42%'), findsOneWidget);

      // Stop asks first; "Keep going" backs out without cancelling.
      Future<void> menu() async {
        await t.longPress(find.text('Moby Dick').last);
        await t.pumpAndSettle();
      }

      await menu();
      await t.tap(find.byKey(const Key('phone-book-stopFile')));
      await t.pumpAndSettle();
      expect(find.text('Stop preparing the audiobook?'), findsOneWidget);
      await t.tap(find.byKey(const Key('keep-export')));
      await t.pumpAndSettle();
      expect(r.api.cancelled, isEmpty);
      await menu();
      await t.tap(find.byKey(const Key('phone-book-stopFile')));
      await t.pumpAndSettle();
      await t.runAsync(() async {
        await t.tap(find.byKey(const Key('stop-export')));
        await Future<void>.delayed(const Duration(milliseconds: 50));
      });
      await t.pump();
      expect(r.api.cancelled, ['j1']);
      expect(find.textContaining('Making a file'), findsNothing);

      r.add('j2');
      r.tracker.exports.first
        ..status = 'failed'
        ..message = 'could not reach engine';
      r.tracker.add(r.tracker.exports.first);
      await t.pump();
      expect(find.text("Couldn't make the file"), findsOneWidget);
      await menu();
      expect(find.byKey(const Key('phone-book-retryFile')), findsOneWidget);
      await t.tap(find.byKey(const Key('phone-book-dismissFile')));
      await t.pumpAndSettle();
      expect(find.text("Couldn't make the file"), findsNothing);
      r.tracker.dispose();
    });

    testWidgets(
      'Downloads shows Preparing / Downloading / files sections, hides empty ones',
      (t) async {
        t.view.physicalSize = const Size(800, 2000);
        t.view.devicePixelRatio = 1;
        addTearDown(t.view.reset);
        final (r, deps) = await pump(t);
        await t.pumpWidget(KotobaApp(deps: deps));
        await t.pumpAndSettle();
        await t.tap(find.text('Downloads').last);
        await t.pumpAndSettle();
        expect(find.text('Nothing on this phone yet'), findsOneWidget);
        expect(find.byKey(const Key('downloads-badge')), findsOneWidget);

        r.add('j1');
        r.tracker.exports.first
          ..status = 'running'
          ..progress = 42
          ..stage = 'synthesizing';
        r.tracker.add(r.tracker.exports.first); // notify
        r.add('j2');
        r.tracker.exports.first
          ..status = 'failed'
          ..message = 'could not reach engine';
        r.tracker.add(r.tracker.exports.first);
        await t.pump();
        expect(find.text('Preparing'), findsOneWidget);
        expect(find.text('Generating audio (42%)'), findsOneWidget);
        expect(find.byType(LinearProgressIndicator), findsOneWidget);
        expect(find.text('Retry'), findsOneWidget);
        expect(find.text('Dismiss'), findsOneWidget);
        expect(find.text('Downloading'), findsNothing);
        expect(find.text('On this phone'), findsNothing);

        // Cancel asks first; "Keep going" backs out without cancelling.
        await t.tap(find.byTooltip('Stop preparing'));
        await t.pumpAndSettle();
        expect(find.text('Stop preparing the audiobook?'), findsOneWidget);
        await t.tap(find.byKey(const Key('keep-export')));
        await t.pumpAndSettle();
        expect(r.api.cancelled, isEmpty);
        await t.tap(find.byTooltip('Stop preparing'));
        await t.pumpAndSettle();
        await t.runAsync(() async {
          await t.tap(find.byKey(const Key('stop-export')));
          await Future<void>.delayed(const Duration(milliseconds: 50));
        });
        await t.pump();
        expect(r.api.cancelled, ['j1']);
        await t.tap(find.text('Dismiss'));
        await t.pump();
        expect(find.text('Preparing'), findsNothing);
        expect(find.text('Nothing on this phone yet'), findsOneWidget);
        r.tracker.dispose();
      },
    );
  });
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
