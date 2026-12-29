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

  /// The computer can't read this file, ever.
  String? broken;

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
  Future<void> cancelExport(String jobId) async {
    if (cancelError != null) throw cancelError!;
    cancelled.add(jobId);
  }

  Object? cancelError;

  @override
  Future<File> download(
    String exportId,
    File dest, {
    ProgressCallback? onProgress,
    CancelToken? cancel,
    Duration stall = kStallTimeout,
  }) async {
    downloaded.add(exportId);
    if (exportId == broken) throw ApiException(500, 'can not read it');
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

  /// The timeline is never answered: the link went silent.
  bool silent = false;
  String? timelineBody;
  Object? timelineError;
  @override
  Future<String?> timelineJson(String exportId) async {
    if (timelineError != null) throw timelineError!;
    if (silent) await Completer<void>().future;
    return timelineBody;
  }

  final acked = <String>[];
  @override
  Future<void> ackInbox(List<String> ids) async => acked.addAll(ids);

  /// What the computer has for the phone, given out until it is acked.
  List<InboxItem> offered = [];
  @override
  Future<List<InboxItem>> inbox({int wait = 25, CancelToken? cancel}) async {
    await Future<void>.delayed(const Duration(milliseconds: 10));
    return [
      for (final i in offered)
        if (!acked.contains(i.id)) i,
    ];
  }

  @override
  Future<void> markDelivered(String exportId) async {
    delivered.add(exportId);
    await deliverHold?.future;
    if (goneThere.contains(exportId)) throw ApiException(404, 'none');
  }

  final unqueued = <String>[];
  @override
  Future<void> stopSynthesizeAll(String docId) async => unqueued.add(docId);

  final delivered = <String>[];
  final goneThere = <String>{};
  Completer<void>? deliverHold;

  /// Holds back the cover, the last thing fetched with a file.
  Completer<void>? coverHold;
  Uint8List? coverBytes;
  @override
  Future<Uint8List?> cover(String docId) async {
    await coverHold?.future;
    return coverBytes;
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

    Iterable<String> parts(Rig r) => r.tmp
        .listSync(recursive: true)
        .map((f) => f.path)
        .where((p) => p.endsWith('.part'));

    Future<InboxManager> offered(
      Rig r, {
      bool starts = true,
      bool closes = false,
    }) async {
      r.api.offered = [
        InboxItem.fromJson(const {
          'id': 'i1',
          'export_id': 'x1',
          'doc_id': 'd1',
          'title': 'Moby Dick',
          'format': 'm4b',
        }),
      ];
      if (starts) r.api.hold = Completer<void>();
      final inbox = InboxManager(
        app: r.app,
        downloads: r.downloads,
        notifier: RecNotifier(),
        retryDelay: const Duration(milliseconds: 20),
      );
      if (!closes) addTearDown(inbox.dispose);
      if (starts) await until(() => parts(r).isNotEmpty);
      return inbox;
    }

    test('the computer sends, once stopped, does not start again', () async {
      final r = await Rig.make();
      await offered(r);
      r.downloads.cancel('x1');
      await until(() => r.api.acked.contains('i1'));
      await Future<void>.delayed(const Duration(milliseconds: 80));
      expect(r.api.downloaded, ['x1']);
      expect(r.downloads.active, isEmpty);
      expect(parts(r), isEmpty);
    });

    test('the computer sends does not bring back a removed book', () async {
      final r = await Rig.make();
      await offered(r);
      await r.downloads.removeFromPhone('d1');
      await until(() => r.api.acked.contains('i1'));
      await Future<void>.delayed(const Duration(milliseconds: 80));
      expect(r.api.downloaded, ['x1']);
      expect(r.downloads.library.contains('d1'), isFalse);
    });

    test(
      'book deleted out of reach leaves the queue once it is back',
      () async {
        final r = await Rig.make();
        await r.downloads.startBook(_doc);
        r.downloads.books['d1']!.queuedByPhone = true;
        r.app
          ..status = ConnStatus.searching
          ..bumpLibrary();
        await r.downloads.deleteBook('d1');
        expect(r.api.unqueued, isEmpty);
        // Also when the app was closed in between.
        final dm = DownloadManager(prefs: r.prefs, baseDir: r.tmp, app: r.app);
        addTearDown(dm.dispose);
        r.app
          ..status = ConnStatus.connected
          ..bumpLibrary();
        await until(() => r.api.unqueued.contains('d1'));
      },
    );

    test(
      'goes on after Kotoba on the computer was away for a moment',
      () async {
        final r = await Rig.make();
        r.downloads.serverRetry = const Duration(milliseconds: 40);
        r.api.failNext = ApiException(502, 'Kotoba api unreachable');
        final done = r.downloads.start(_doc, item);
        await Future<void>.delayed(const Duration(milliseconds: 20));
        expect(r.downloads.active['x1']!.status, ActiveStatus.running);
        await done;
        expect(r.downloads.forExport('x1'), isNotNull);
      },
    );

    test('the computer sends that fails says so, and is tried again', () async {
      final r = await Rig.make();
      r.api.failNext = FileSystemException(
        'write',
        'x',
        const OSError('No space left on device', 28),
      );
      final inbox = await offered(r, starts: false);
      await until(
        () => r.downloads.active['x1']?.status == ActiveStatus.failed,
      );
      expect(r.downloads.active['x1']!.error, contains('full'));
      await until(() => r.downloads.forExport('x1') != null);
      expect(r.downloads.active, isEmpty);
      expect(inbox.received, ['Moby Dick']);
    });

    test('left half done and offered no more goes after a week', () async {
      final r = await Rig.make();
      final old = File('${r.tmp.path}/downloads/gone/a.m4b.part')
        ..createSync(recursive: true);
      final young = File('${r.tmp.path}/downloads/new/a.m4b.part')
        ..createSync(recursive: true);
      old.setLastModifiedSync(DateTime.now().subtract(const Duration(days: 8)));
      final dm = DownloadManager(prefs: r.prefs, baseDir: r.tmp, app: r.app);
      addTearDown(dm.dispose);
      await until(() => !old.parent.existsSync());
      expect(young.existsSync(), isTrue);
    });

    test('that failed leaves nothing behind once dismissed', () async {
      final r = await Rig.make();
      r.api.failNext = ApiException(400, 'boom');
      await r.downloads.start(_doc, item);
      final part = File('${r.tmp.path}/downloads/x1/Moby Dick.m4b.part');
      part.createSync(recursive: true);
      r.downloads.cancel('x1');
      expect(r.downloads.active, isEmpty);
      await until(() => !part.parent.existsSync());
    });

    test('is there at once when the connection goes right after it, and gets '
        'its timeline later', () async {
      final r = await Rig.make();
      r.api
        ..silent = true
        ..timelineBody = '{}';
      final done = r.downloads.start(_doc, item);
      await until(
        () => File('${r.tmp.path}/downloads/x1/Moby Dick.m4b').existsSync(),
      );
      r.app
        ..status = ConnStatus.searching
        ..bumpLibrary();
      await done;
      expect(r.downloads.forExport('x1')!.timelinePath, isNull);
      expect(r.api.delivered, isEmpty); // the computer keeps its copy
      r.api.silent = false;
      r.app
        ..status = ConnStatus.connected
        ..bumpLibrary();
      await until(() => r.api.delivered.contains('x1'));
      expect(
        File(r.downloads.forExport('x1')!.timelinePath!).readAsStringSync(),
        '{}',
      );
    });

    test('of a book removed meanwhile does not come back', () async {
      final r = await Rig.make();
      r.api
        ..coverHold = Completer<void>()
        ..coverBytes = Uint8List(3);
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
      await Future<void>.delayed(const Duration(milliseconds: 60));
      expect(r.downloads.coverFile('d1').existsSync(), isFalse);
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

    void link(Rig r, ConnStatus s) {
      r.app.status = s;
      r.app.bumpLibrary(); // tells its listeners
    }

    /// The app is closed and opened again.
    DownloadManager reopened(Rig r) {
      final dm = DownloadManager(prefs: r.prefs, baseDir: r.tmp, app: r.app);
      addTearDown(dm.dispose);
      return r.downloads = dm;
    }

    test('stopped out of reach stays stopped after a restart', () async {
      final r = await Rig.make();
      (await offered(r, closes: true)).dispose();
      link(r, ConnStatus.searching);
      r.downloads.cancel('x1');
      await until(() => r.downloads.active.isEmpty);
      r.api.hold = null;
      reopened(r);
      link(r, ConnStatus.connected);
      await offered(r, starts: false);
      await until(() => r.api.acked.contains('i1'));
      expect(r.api.downloaded, ['x1']);
      expect(r.downloads.downloads, isEmpty);
    });

    test('stopped here comes when the computer sends it again', () async {
      final r = await Rig.make();
      await offered(r);
      r.downloads.cancel('x1');
      await until(() => r.api.acked.contains('i1'));
      r.api.hold = null;
      r.api.offered = [
        InboxItem.fromJson(const {
          'id': 'i2',
          'export_id': 'x1',
          'doc_id': 'd1',
          'title': 'Moby Dick',
          'format': 'm4b',
        }),
      ];
      await until(() => r.downloads.forExport('x1') != null);
    });

    test('stopped before the phone heard it was done stays away', () async {
      final r = await Rig.make();
      r.add('x1');
      await offered(r);
      r.tracker.cancelDownload('x1');
      await until(() => r.api.acked.contains('i1'));
      r.api.hold = null;
      r.api.jobs['x1'] = job('x1', 'done', p: 100);
      await r.tracker.tick();
      r.clock = r.clock.add(const Duration(minutes: 1));
      await r.tracker.tick();
      await Future<void>.delayed(const Duration(milliseconds: 60));
      expect(r.api.downloaded, ['x1']);
      expect(r.tracker.exports, isEmpty);
    });

    test('deleted here before the computer heard it came stays away', () async {
      final r = await Rig.make();
      await r.downloads.start(_doc, item);
      r.downloads.pendingDelivered.add('x1'); // lost the computer just then
      await r.downloads.delete(r.downloads.forExport('x1')!);
      await offered(r, starts: false);
      await until(() => r.api.acked.contains('i1'));
      expect(r.api.downloaded, ['x1']);
      expect(r.downloads.downloads, isEmpty);
    });

    test('does not wait for a computer that was unpaired', () async {
      final r = await Rig.make();
      r.api.failNext = const SocketException('reset');
      final done = r.downloads.start(_doc, item);
      await until(() => r.app.status == ConnStatus.searching);
      await r.app.forget();
      await done.timeout(const Duration(seconds: 1));
    });

    test('stopped while its text comes in is gone at once', () async {
      final r = await Rig.make();
      r.api.silent = true;
      final done = r.downloads.start(_doc, item);
      final folder = Directory('${r.tmp.path}/downloads/x1');
      await until(() => File('${folder.path}/Moby Dick.m4b').existsSync());
      r.downloads.cancel('x1');
      await done.timeout(const Duration(seconds: 1));
      expect(r.downloads.active, isEmpty);
      expect(folder.existsSync(), isFalse);
      expect(r.downloads.downloads, isEmpty);
    });

    test('stopped and asked for again at once comes', () async {
      final r = await Rig.make();
      r.api.hold = Completer<void>();
      final first = r.downloads.start(_doc, item);
      await until(() => parts(r).isNotEmpty);
      r.downloads.cancel('x1');
      r.api.hold = null;
      await r.downloads.start(_doc, item);
      await first;
      expect(r.downloads.forExport('x1'), isNotNull);
      expect(File(r.downloads.forExport('x1')!.path).existsSync(), isTrue);
      expect(r.downloads.active, isEmpty);
    });

    test('stopped being made does not show again', () async {
      final r = await Rig.make();
      r.add('x1');
      r.api.running = [run('x1')]; // the computer's list is a bit behind
      await r.tracker.cancel('x1');
      r.add('x2');
      await r.tracker.tick();
      expect(r.tracker.byJob('x1'), isNull);
    });

    test('done just as it is stopped stays away', () async {
      final r = await Rig.make();
      r.add('x1');
      r.api.cancelError = ApiException(409, 'not running');
      await r.tracker.cancel('x1');
      expect(r.tracker.exports, isEmpty);
      await offered(r, starts: false);
      await until(() => r.api.acked.contains('i1'));
      expect(r.api.downloaded, isEmpty);
    });

    test('that is here is told at once, and once', () async {
      final r = await Rig.make();
      r.add('x1'); // still "being made", as far as the phone knows
      await r.downloads.start(_doc, item);
      expect(r.notifier.shown, ['Moby Dick is ready to play']);
      r.api.running = [run('x1')];
      r.add('x2');
      await r.tracker.tick();
      r.api
        ..running = []
        ..jobs['x1'] = job('x1', 'done', p: 100);
      await r.tracker.tick();
      await r.tracker.tick();
      expect(r.notifier.shown, ['Moby Dick is ready to play']);
    });

    test('the computer no longer has is not offered again', () async {
      for (final status in [410, 404]) {
        final r = await Rig.make();
        r.add('x1');
        r.api.jobs['x1'] = job('x1', 'done', p: 100);
        await r.tracker.tick();
        r.clock = r.clock.add(const Duration(minutes: 1));
        r.api.failNext = ApiException(status, 'gone');
        await r.tracker.tick();
        await until(
          () => r.downloads.active['x1']?.status == ActiveStatus.failed,
        );
        await until(() => r.tracker.exports.isEmpty);
        expect(
          r.downloads.active['x1']!.error,
          DownloadManager.removedFromComputerText,
        );
      }
    });

    test('of the same book as M4B and MP3: the MP3 waits while the M4B is '
        'tried again', () async {
      final r = await Rig.make();
      r.api.failNext = FileSystemException(
        'write',
        'x',
        const OSError('No space left on device', 28),
      );
      final inbox = await offered(r, starts: false);
      r.api.offered = [
        ...r.api.offered,
        InboxItem.fromJson(const {
          'id': 'i2',
          'export_id': 'x2',
          'doc_id': 'd1',
          'title': 'Moby Dick',
          'format': 'mp3',
        }),
      ];
      await until(() => r.api.acked.length == 2);
      expect(inbox.received, ['Moby Dick']);
      expect(r.api.downloaded, ['x1', 'x1']);
      expect(r.downloads.active, isEmpty);
    });

    /// Made on the computer, and the phone knows it.
    Future<void> made(Rig r) async {
      r.add('x1');
      r.api.jobs['x1'] = job('x1', 'done', p: 100);
      await r.tracker.tick();
      expect(r.tracker.byJob('x1')!.isDone, isTrue);
    }

    test('ready but not coming in yet, cancelled, stays away', () async {
      final r = await Rig.make();
      await made(r);
      r.tracker.cancelDownload('x1');
      expect(r.tracker.exports, isEmpty);
      reopened(r); // also after a restart
      await offered(r, starts: false);
      await until(() => r.api.acked.contains('i1'));
      expect(r.api.downloaded, isEmpty);
    });

    test('that failed to come in stays away once dismissed', () async {
      final r = await Rig.make();
      await made(r);
      r.clock = r.clock.add(const Duration(minutes: 1));
      r.api.failNext = ApiException(400, 'boom');
      await r.tracker.tick();
      await until(
        () => r.downloads.active['x1']?.status == ActiveStatus.failed,
      );
      r.tracker.cancelDownload('x1');
      expect(r.downloads.active, isEmpty);
      await r.tracker.tick();
      reopened(r); // also after a restart
      final again = r.newTracker();
      r.clock = r.clock.add(const Duration(minutes: 1));
      await again.tick();
      expect(again.exports, isEmpty);
      await offered(r, starts: false);
      await until(() => r.api.acked.contains('i1'));
      expect(r.api.downloaded, ['x1']);
    });

    test('being made that could not be stopped goes on, and comes', () async {
      final r = await Rig.make();
      r.add('x1');
      r.api.cancelError = const SocketException('out of reach');
      await r.tracker.cancel('x1');
      expect(r.tracker.byJob('x1')!.isRunning, isTrue); // the screen says so
      expect(r.downloads.refused, isEmpty);
      link(r, ConnStatus.connected);
      await offered(r, starts: false);
      await until(() => r.downloads.forExport('x1') != null);
      expect(r.tracker.exports, isEmpty);
    });

    test(
      'the computer can not read does not keep the others waiting',
      () async {
        final r = await Rig.make();
        r.downloads.serverRetry = const Duration(milliseconds: 5);
        r.api.broken = 'x1';
        await offered(r, starts: false);
        r.api.offered = [
          ...r.api.offered,
          InboxItem.fromJson(const {
            'id': 'i2',
            'export_id': 'x2',
            'doc_id': 'd2',
            'title': 'Emma',
            'format': 'm4b',
          }),
        ];
        await until(() => r.downloads.forExport('x2') != null);
        expect(r.downloads.active['x1']!.status, ActiveStatus.failed);
      },
    );

    test('that comes in while the app closes breaks nothing', () async {
      final r = await Rig.make();
      final inbox = await offered(r, closes: true);
      inbox.dispose();
      r.api.hold!.complete();
      await until(() => r.downloads.forExport('x1') != null);
      // An error after the dispose would fail this test.
      await until(() => r.api.acked.contains('i1'));
    });

    test('gets its timeline also when the link never went', () async {
      final r = await Rig.make();
      r.downloads.extrasRetry = const Duration(milliseconds: 40);
      r.api
        ..timelineBody = '{}'
        ..timelineError = ApiException(502, 'Kotoba api unreachable');
      await r.downloads.start(_doc, item);
      expect(r.downloads.forExport('x1')!.timelinePath, isNull);
      r.api.timelineError = null;
      await until(() => r.downloads.forExport('x1')!.timelinePath != null);
      await until(() => r.api.delivered.contains('x1'));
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
