import 'dart:async';
import 'dart:convert';

import 'package:flutter/widgets.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../platform.dart';
import '../protocol/models.dart';
import 'app_state.dart';
import 'download_manager.dart';

/// An export started from this phone, tracked until its file is on the phone.
class TrackedExport {
  TrackedExport({
    required this.jobId,
    required this.docId,
    required this.title,
    required this.format,
    required this.startedAt,
    this.status = 'pending',
    this.progress = 0,
    this.stage,
    this.message,
    this.doneAt,
    this.chapterIds,
    this.chapters,
  });

  final String jobId;
  final String docId;
  final String title;
  final String format;
  final DateTime startedAt;

  /// The selected chapters and their name ("Chapters 3-4"); null: the whole
  /// book.
  final List<String>? chapterIds;
  String? chapters;

  /// "Moby Dick", or "Moby Dick, Chapters 3-4".
  String get name => chapters == null ? title : '$title, $chapters';

  /// pending | running | done | failed
  String status;

  /// Raw api value, 0-100 percent. Use [fraction].
  double progress;
  String? stage;
  String? message;

  /// When we first saw it done (starts the inbox grace period).
  DateTime? doneAt;

  double get fraction => progressToFraction(progress);
  bool get isRunning => status == 'pending' || status == 'running';
  bool get isDone => status == 'done';
  bool get isFailed => status == 'failed';

  Map<String, dynamic> toJson() => {
    'job_id': jobId,
    'doc_id': docId,
    'title': title,
    'format': format,
    'started_at': startedAt.toIso8601String(),
    'status': status,
    'progress': progress,
    'stage': stage,
    'message': message,
    'done_at': doneAt?.toIso8601String(),
    'chapter_ids': ?chapterIds,
    'chapters': ?chapters,
  };

  factory TrackedExport.fromJson(Map<String, dynamic> j) => TrackedExport(
    jobId: j['job_id'] as String,
    docId: (j['doc_id'] as String?) ?? '',
    title: (j['title'] as String?) ?? 'Audiobook',
    format: (j['format'] as String?) ?? 'm4b',
    startedAt:
        DateTime.tryParse((j['started_at'] as String?) ?? '') ?? DateTime.now(),
    status: (j['status'] as String?) ?? 'running',
    progress: (j['progress'] as num?)?.toDouble() ?? 0,
    stage: j['stage'] as String?,
    message: j['message'] as String?,
    doneAt: DateTime.tryParse((j['done_at'] as String?) ?? ''),
    chapterIds: (j['chapter_ids'] as List?)?.cast<String>(),
    chapters: j['chapters'] as String?,
  );
}

/// Exports started from the phone run on the desktop and finish whenever;
/// this keeps them (persistently), follows their progress while connected and
/// foregrounded, and hands finished ones to the download side: the desktop
/// queues them into this phone's inbox, and if that has not delivered shortly
/// after "done" the file is downloaded directly. Never both.
class ExportTracker extends ChangeNotifier with WidgetsBindingObserver {
  ExportTracker({
    required this.prefs,
    required this.app,
    required this.downloads,
    Notifier? notifier,
    this.pollInterval = const Duration(seconds: 3),
    this.errorBackoff = const Duration(seconds: 5),
    this.handoffDelay = const Duration(seconds: 20),
    DateTime Function()? now,
  }) : _notifier = notifier ?? NoopNotifier(),
       _now = now ?? DateTime.now {
    _load();
    app.addListener(_onApp);
    downloads.addListener(_onDownloads);
    _wasConnected = app.isConnected;
    _adopt = app.isConnected && hasRunning;
    _onDownloads();
    _schedule(Duration.zero);
  }

  static const _key = 'tracked_exports';

  final SharedPreferences prefs;
  final AppState app;
  final DownloadManager downloads;
  final Notifier _notifier;
  final Duration pollInterval;
  final Duration errorBackoff;

  /// How long after "done" the inbox gets to deliver before we download.
  final Duration handoffDelay;
  final DateTime Function() _now;

  final List<TrackedExport> exports = [];
  Timer? _timer;
  bool _ticking = false;
  bool _disposed = false;
  bool _foreground = true;
  bool _wasConnected = false;
  bool _observing = false;

  /// Desktop without `/phone/v1/exports/running`: poll `/api/jobs/{id}`.
  bool legacy = false;

  /// Ask the desktop's running list once even with nothing tracked.
  bool _adopt = false;
  final Set<String> _handing = {};

  List<TrackedExport> get running => [
    for (final e in exports)
      if (e.isRunning) e,
  ];

  /// Something is being prepared or still has to be handed to a download.
  bool get hasRunning => exports.any((e) => e.isRunning || e.isDone);

  TrackedExport? byJob(String jobId) {
    for (final e in exports) {
      if (e.jobId == jobId) return e;
    }
    return null;
  }

  /// Rows for one document, newest first.
  List<TrackedExport> forDoc(String docId) => [
    for (final e in exports)
      if (e.docId == docId) e,
  ];

  bool isTracked(String jobId) => byJob(jobId) != null;

  void _load() {
    final raw = prefs.getString(_key);
    if (raw == null) return;
    try {
      for (final j in jsonDecode(raw) as List) {
        exports.add(TrackedExport.fromJson(j as Map<String, dynamic>));
      }
    } catch (_) {}
  }

  Future<void> _save() =>
      prefs.setString(_key, jsonEncode([for (final e in exports) e.toJson()]));

  void _changed() {
    if (_disposed) return;
    unawaited(_save());
    notifyListeners();
  }

  // ---- lifecycle ----

  void attachLifecycle() {
    WidgetsBinding.instance.addObserver(this);
    _observing = true;
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) {
      _foreground = true;
      _adopt = true;
      _schedule(Duration.zero);
    } else if (state == AppLifecycleState.paused ||
        state == AppLifecycleState.hidden) {
      _foreground = false;
      _timer?.cancel();
    }
  }

  void _onApp() {
    final c = app.isConnected;
    if (c && !_wasConnected) {
      legacy = false; // maybe a newer desktop now
      _adopt = true;
      _schedule(Duration.zero);
    } else if (!c) {
      _timer?.cancel();
    }
    _wasConnected = c;
  }

  bool get _active => !_disposed && _foreground && app.isConnected;

  void _schedule(Duration d) {
    _timer?.cancel();
    if (!_active) return;
    if (!_adopt && !hasRunning) return;
    _timer = Timer(d, () => unawaited(tick()));
  }

  // ---- mutations ----

  void add(TrackedExport e) {
    downloads.accept(e.jobId);
    exports.removeWhere((x) => x.jobId == e.jobId);
    exports.insert(0, e);
    _changed();
    _schedule(pollInterval);
  }

  void dismiss(String jobId) {
    exports.removeWhere((e) => e.jobId == jobId);
    _handing.remove(jobId);
    _changed();
  }

  /// The user cancelled the transfer of a finished export to this phone:
  /// it is not downloaded again (not even after a restart), and its partial
  /// file is deleted.
  void cancelDownload(String jobId) {
    downloads.cancel(jobId);
    // Also one that isn't "done" here yet: its file was coming in already.
    if (byJob(jobId) != null) dismiss(jobId);
  }

  Future<void> cancel(String jobId) async {
    try {
      await app.api?.cancelExport(jobId);
    } on ApiException catch (e) {
      // 404, 409: it was done just before, or is no longer there.
      if (!e.notFound && e.status != 409) {
        app.noteTransportError(e);
        return;
      }
    } catch (e) {
      app.noteTransportError(e);
      return;
    }
    // The computer's list can be a bit behind, and its file made already.
    downloads.refuse(jobId);
    dismiss(jobId);
  }

  /// Re-POSTs a failed export; the row is replaced by the new job.
  /// Returns false (row kept) when the desktop could not be asked.
  Future<bool> retry(String jobId) async {
    final old = byJob(jobId);
    final api = app.api;
    if (old == null || api == null) return false;
    try {
      final id = await api.startExport(
        old.docId,
        old.format,
        chapterIds: old.chapterIds,
      );
      exports.removeWhere((x) => x.jobId == jobId);
      add(
        TrackedExport(
          jobId: id,
          docId: old.docId,
          title: old.title,
          format: old.format,
          startedAt: _now(),
          chapterIds: old.chapterIds,
          chapters: old.chapters,
        ),
      );
      return true;
    } catch (e) {
      app.noteTransportError(e);
      return false;
    }
  }

  // ---- polling ----

  /// One poll round. Public so tests can drive it without timers.
  Future<void> tick() async {
    if (_ticking || _disposed) return;
    _ticking = true;
    var ok = true;
    try {
      if (_active) ok = await _poll();
      // The file of a quick export can be here before we hear it is done.
      _onDownloads();
      await _handoff();
    } finally {
      _ticking = false;
    }
    _schedule(ok ? pollInterval : errorBackoff);
  }

  Future<bool> _poll() async {
    final api = app.api;
    if (api == null) return true;
    final active = running;
    if (active.isEmpty && !_adopt) return true;
    try {
      if (!legacy) {
        try {
          final list = await api.runningExports();
          _adopt = false;
          final seen = <String>{};
          for (final it in list) {
            seen.add(it.jobId);
            _applyRunning(it);
          }
          for (final r in active) {
            if (!seen.contains(r.jobId)) await _resolve(r);
          }
          return true;
        } on ApiException catch (e) {
          if (!e.notFound) rethrow;
          legacy = true;
        }
      }
      _adopt = false;
      for (final r in active) {
        await _resolve(r);
      }
      return true;
    } catch (e) {
      app.noteTransportError(e);
      return false;
    }
  }

  void _applyRunning(RunningExport it) {
    // The computer's list is a few seconds behind.
    if (downloads.forExport(it.jobId) != null ||
        downloads.refused.contains(it.jobId)) {
      return;
    }
    var row = byJob(it.jobId);
    if (row == null) {
      row = TrackedExport(
        jobId: it.jobId,
        docId: it.docId,
        title: it.title ?? 'Audiobook',
        format: it.format ?? 'm4b',
        startedAt: _now(),
      );
      exports.insert(0, row);
    }
    if (row.isDone || row.isFailed) return;
    row.status = it.status == 'pending' ? 'pending' : 'running';
    row.progress = it.progress;
    row.stage = it.stage ?? row.stage;
    row.message = it.message;
    row.chapters = it.chapters ?? row.chapters;
    _changed();
  }

  /// A tracked job that is not in the running list (or the legacy path):
  /// ask the job itself what happened.
  Future<void> _resolve(TrackedExport r) async {
    final JobInfo j;
    try {
      j = await app.api!.getJob(r.jobId);
    } on ApiException catch (e) {
      if (e.notFound) {
        dismiss(r.jobId); // the desktop forgot it
        return;
      }
      rethrow;
    }
    switch (j.status) {
      case 'done':
        r.status = 'done';
        r.progress = 100;
        r.doneAt ??= _now();
      case 'failed':
        r.status = 'failed';
        r.message = j.message;
      case 'cancelled':
        exports.removeWhere((x) => x.jobId == r.jobId);
      default:
        r.status = j.status == 'pending' ? 'pending' : 'running';
        r.progress = j.progress;
        r.message = j.message;
    }
    _changed();
  }

  // ---- hand-off to downloads ----

  /// Rows whose file is here (whatever the row says: the file can come
  /// before we hear it is done), and those the user doesn't want any more.
  void _onDownloads() {
    if (exports.isEmpty) return;
    final refused = downloads.refused;
    final here = <TrackedExport>[], unwanted = <TrackedExport>[];
    for (final e in exports) {
      if (downloads.forExport(e.jobId) != null) {
        here.add(e);
      } else if (refused.contains(e.jobId)) {
        unwanted.add(e);
      }
    }
    if (here.isEmpty && unwanted.isEmpty) return;
    for (final e in [...here, ...unwanted]) {
      exports.removeWhere((x) => x.jobId == e.jobId);
      _handing.remove(e.jobId);
    }
    for (final e in here) {
      unawaited(_notifier.show('Kotoba', '${e.name} is ready to play'));
    }
    _changed();
  }

  Future<void> _handoff() async {
    for (final e in List.of(exports)) {
      if (!e.isDone || downloads.forExport(e.jobId) != null) continue;
      final doneAt = e.doneAt ?? (e.doneAt = _now());
      if (_now().difference(doneAt) < handoffDelay) continue;
      final a = downloads.active[e.jobId];
      if (a != null && a.status == ActiveStatus.running) {
        continue; // inbox is on it
      }
      if (!_handing.add(e.jobId)) continue;
      unawaited(_download(e));
    }
  }

  Future<void> _download(TrackedExport e) async {
    final doc = DocSummary(
      id: e.docId,
      title: e.title,
      filename: '',
      format: e.format,
      status: 'ready',
      hasCover: false,
    );
    await downloads.start(
      doc,
      ExportItem(
        jobId: e.jobId,
        status: 'done',
        progress: 100,
        format: e.format,
        chapterIds: e.chapterIds,
        chapters: e.chapters,
      ),
    );
    // A failed attempt stays in `_handing` (no automatic retry loop); the row
    // offers "Retry" and the failure shows in the downloads list. Not for one
    // the computer no longer has: the downloads list says so.
    if (downloads.active[e.jobId]?.gone ?? false) dismiss(e.jobId);
    _onDownloads();
  }

  /// "Download again" for a done row whose direct download failed.
  Future<void> retryDownload(String jobId) async {
    final e = byJob(jobId);
    if (e == null) return;
    downloads.dismissFailed(jobId, keepPart: true);
    _handing.add(jobId);
    await _download(e);
  }

  @override
  void dispose() {
    if (_disposed) return;
    _disposed = true;
    _timer?.cancel();
    app.removeListener(_onApp);
    downloads.removeListener(_onDownloads);
    if (_observing) WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }
}
