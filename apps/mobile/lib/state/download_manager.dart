import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:flutter/widgets.dart' hide KeepAlive;
import 'package:path/path.dart' as p;
import 'package:shared_preferences/shared_preferences.dart';

import '../logic/download_text.dart';
import '../platform.dart';
import '../protocol/download_api.dart';
import '../protocol/kotoba_api.dart';
import '../protocol/models.dart';
import '../player/text_source.dart';
import '../storage/chunk_store.dart';
import '../storage/download.dart';
import 'app_state.dart';
import 'chunk_downloader.dart';

enum ActiveStatus { running, failed }

class ActiveDownload {
  ActiveDownload(this.exportId, this.docId, this.docTitle, this.format);
  final String exportId;
  final String docId;
  final String docTitle;
  final String format;
  int done = 0;
  int? total;
  ActiveStatus status = ActiveStatus.running;
  String? error;
  final CancelToken cancel = CancelToken();
  double? get fraction => total == null || total == 0 ? null : done / total!;
}

/// Downloads exports with the pinned Dart client (resumable `.part` files)
/// while a foreground service keeps the process alive.
class DownloadManager extends ChangeNotifier with WidgetsBindingObserver {
  DownloadManager({
    required this._prefs,
    required this.baseDir,
    required this.app,
    KeepAlive? keepAlive,
    BackgroundAllowance? background,
    DownloadApi Function(KotobaApi api)? downloadApi,
  }) : _keepAlive = keepAlive ?? NoopKeepAlive(),
       _background = background ?? NoopBackgroundAllowance(),
       _downloadApi = downloadApi ?? KotobaDownloadApi.new,
       chunkStore = ChunkStore(baseDir) {
    _load();
    _loadBooks();
    unawaited(refreshBackgroundAllowed());
    app.addListener(_onApp);
    _onApp();
  }

  /// Shown when the desktop no longer has the export (410 Gone).
  static const removedFromComputerText =
      'Removed from your computer — prepare it again';

  final SharedPreferences _prefs;
  final Directory baseDir;
  final AppState app;
  final KeepAlive _keepAlive;
  final BackgroundAllowance _background;

  static const _askedKey = 'background_allowance_asked';

  /// Whether Android lets downloads continue with the screen off (true when
  /// unknown). Refreshed on construction, on app resume and after a request.
  bool backgroundAllowed = true;

  Future<void> refreshBackgroundAllowed() async {
    final v = await _background.isAllowed();
    if (v != backgroundAllowed) {
      backgroundAllowed = v;
      notifyListeners();
    }
  }

  /// Shows Android's request (Settings row / Downloads hint).
  Future<void> requestBackgroundAllowance() async {
    await _background.request();
    await refreshBackgroundAllowed();
  }

  /// Asks once per install, when a download starts and it matters. Never
  /// blocks the download.
  Future<void> _askBackgroundOnce() async {
    await refreshBackgroundAllowed();
    if (backgroundAllowed || _prefs.getBool(_askedKey) == true) return;
    await _prefs.setBool(_askedKey, true);
    await _background.request();
  }

  /// Re-checks the allowance when the app comes back (the user may have
  /// changed it in Android's settings).
  void attachLifecycle() => WidgetsBinding.instance.addObserver(this);

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) {
      unawaited(refreshBackgroundAllowed());
    }
  }

  final DownloadApi Function(KotobaApi api) _downloadApi;

  /// The phone's chunk-by-chunk copies of books (see [startBook]).
  final ChunkStore chunkStore;
  static const _key = 'download_index';
  static const _booksKey = 'chunk_books';
  static const _pendingKey = 'pending_delivered';

  /// Export ids saved on the phone whose `delivered` call has not succeeded yet.
  final Set<String> pendingDelivered = {};
  bool _flushing = false;
  bool _wasConnected = false;

  final List<Download> downloads = [];
  final Map<String, ActiveDownload> active = {};

  void _load() {
    pendingDelivered.addAll(_prefs.getStringList(_pendingKey) ?? const []);
    final raw = _prefs.getString(_key);
    if (raw == null) return;
    try {
      for (final j in jsonDecode(raw) as List) {
        final d = Download.fromJson(j as Map<String, dynamic>);
        if (File(d.path).existsSync()) downloads.add(d);
      }
    } catch (_) {}
  }

  Future<void> _save() => _prefs.setString(
    _key,
    jsonEncode([for (final d in downloads) d.toJson()]),
  );

  Future<void> _savePending() =>
      _prefs.setStringList(_pendingKey, pendingDelivered.toList());

  void _onApp() {
    final c = app.isConnected;
    if (c && !_wasConnected) unawaited(flushDelivered());
    if (c != _wasConnected) {
      for (final b in books.values) {
        b.connectionChanged();
      }
    }
    _wasConnected = c;
  }

  // --- progressive (chunk by chunk) downloads ---------------------------

  /// Books being (or done being) saved chunk by chunk, by doc id.
  final Map<String, BookDownloader> books = {};
  final Set<String> _pausedBooks = {};
  bool isPaused(String docId) => _pausedBooks.contains(docId);
  bool _kaOn = false;
  Timer? _kaTimer;
  DateTime _kaAt = DateTime.fromMillisecondsSinceEpoch(0);

  void _loadBooks() {
    final raw = _prefs.getString(_booksKey);
    if (raw == null) return;
    try {
      for (final j in jsonDecode(raw) as List) {
        final m = j as Map<String, dynamic>;
        final id = m['doc_id'] as String;
        if (m['paused'] == true) _pausedBooks.add(id);
        _attach(id, m['title'] as String? ?? '', start: m['paused'] != true);
      }
    } catch (_) {}
  }

  Future<void> _saveBooks() => _prefs.setString(
    _booksKey,
    jsonEncode([
      for (final b in books.values)
        {
          'doc_id': b.docId,
          'title': b.title,
          'paused': _pausedBooks.contains(b.docId),
        },
    ]),
  );

  BookDownloader _attach(String docId, String title, {bool start = true}) {
    final b = BookDownloader(
      docId: docId,
      title: title,
      store: chunkStore,
      api: () {
        final a = app.api;
        return a == null || !app.isConnected ? null : _downloadApi(a);
      },
      saveCover: (bytes) => saveCover(docId, bytes),
      onTransportError: app.noteTransportError,
    );
    b.addListener(_onBook);
    books[docId] = b;
    if (start) {
      b.start();
    } else {
      unawaited(b.restorePaused());
    }
    return b;
  }

  void _onBook() {
    _syncKeepAlive();
    notifyListeners();
  }

  /// Keeps the foreground service up while any book is being saved (or the
  /// computer is still preparing parts of it and we are connected).
  void _syncKeepAlive() {
    final active = books.values.where((b) => b.isActive).toList();
    final on = active.isNotEmpty;
    if (on && !_kaOn) {
      _kaOn = true;
      _kaAt = DateTime.now();
      unawaited(_keepAlive.begin(_kaText(active)));
    } else if (!on && _kaOn) {
      _kaOn = false;
      unawaited(_keepAlive.end());
    } else if (on &&
        DateTime.now().difference(_kaAt) > const Duration(seconds: 3)) {
      _kaAt = DateTime.now();
      unawaited(_keepAlive.update(_kaText(active)));
    } else if (on) {
      // Throttled: make sure the latest count still goes out.
      _kaTimer ??= Timer(const Duration(seconds: 3), () {
        _kaTimer = null;
        if (!_kaOn) return;
        final now = books.values.where((b) => b.isActive).toList();
        if (now.isEmpty) return;
        _kaAt = DateTime.now();
        unawaited(_keepAlive.update(_kaText(now)));
      });
    }
    if (!on) {
      _kaTimer?.cancel();
      _kaTimer = null;
    }
  }

  String _kaText(List<BookDownloader> active) {
    final b = active.first;
    return keepAliveText(
      b.title,
      b.progress,
      storageFull: b.status == BookDownloadStatus.storageFull,
    );
  }

  /// "Download for offline listening": saves [doc] on the phone chunk by
  /// chunk while the computer is still synthesizing it. Safe to call again
  /// (resumes a paused or interrupted one).
  Future<void> startBook(DocSummary doc) async {
    final have = books[doc.id];
    _pausedBooks.remove(doc.id);
    if (have != null) {
      have.resume();
    } else {
      _attach(doc.id, doc.title);
    }
    await _saveBooks();
    notifyListeners();
    unawaited(_askBackgroundOnce());
  }

  Future<void> pauseBook(String docId) async {
    _pausedBooks.add(docId);
    books[docId]?.pause();
    await _saveBooks();
    notifyListeners();
  }

  Future<void> resumeBook(String docId) async {
    _pausedBooks.remove(docId);
    books[docId]?.resume();
    await _saveBooks();
    notifyListeners();
  }

  /// Removes the book's chunk copy from the phone.
  Future<void> deleteBook(String docId) async {
    final b = books.remove(docId);
    _pausedBooks.remove(docId);
    if (b != null) {
      b.removeListener(_onBook);
      b.dispose();
    }
    await chunkStore.deleteBook(docId);
    if (!downloads.any((d) => d.docId == docId)) {
      try {
        await coverFile(docId).delete();
      } catch (_) {}
    }
    await _saveBooks();
    _syncKeepAlive();
    notifyListeners();
  }

  /// Best-effort `delivered` calls for everything still pending.
  Future<void> flushDelivered() async {
    if (_flushing) return;
    _flushing = true;
    try {
      for (final id in pendingDelivered.toList()) {
        final api = app.api;
        if (api == null || !app.isConnected) break;
        try {
          await api.markDelivered(id);
          pendingDelivered.remove(id);
          await _savePending();
        } on ApiException catch (e) {
          if (e.unauthorized) app.noteTransportError(e);
          // 501 (older desktop) / 5xx: keep it for the next connect.
        } catch (_) {
          break; // offline: retry on next connect
        }
      }
    } finally {
      _flushing = false;
    }
  }

  Download? forExport(String exportId) {
    for (final d in downloads) {
      if (d.exportId == exportId) return d;
    }
    return null;
  }

  /// Total size of everything saved on this phone: audiobook files plus
  /// chunk-by-chunk books.
  int get totalBytes =>
      downloads.fold(0, (a, d) => a + d.sizeBytes) +
      books.values.fold(0, (a, b) => a + b.progress.bytes);

  bool hasDownloadFor(String docId) =>
      downloads.any((d) => d.docId == docId) || books.containsKey(docId);

  /// The cover is stored next to the audio so it shows offline.
  File coverFile(String docId) =>
      File(p.join(baseDir.path, 'covers', '${safeName(docId)}.img'));

  Future<Uint8List?> savedCover(String docId) async {
    try {
      final f = coverFile(docId);
      if (await f.exists()) return await f.readAsBytes();
    } catch (_) {}
    return null;
  }

  Future<void> saveCover(String docId, Uint8List bytes) async {
    try {
      final f = coverFile(docId);
      await f.parent.create(recursive: true);
      await f.writeAsBytes(bytes, flush: true);
    } catch (_) {}
  }

  static String safeName(String s) {
    final c = s.replaceAll(RegExp(r'[^A-Za-z0-9 ._-]+'), '_').trim();
    // Empty or all dots ("..") would escape/alias the directory.
    return c.isEmpty || RegExp(r'^\.+$').hasMatch(c) ? 'audiobook' : c;
  }

  /// Starts (or resumes) downloading [item] of [doc]. Returns when finished.
  Future<void> start(DocSummary doc, ExportItem item) async {
    final api = app.api;
    if (api == null ||
        active.containsKey(item.jobId) &&
            active[item.jobId]!.status == ActiveStatus.running) {
      return;
    }
    final a = ActiveDownload(
      item.jobId,
      doc.id,
      doc.title,
      item.format ?? 'm4b',
    );
    active[item.jobId] = a;
    notifyListeners();
    final name = safeName(item.filename ?? '${doc.title}.${a.format}');
    final dest = File(
      p.join(baseDir.path, 'downloads', safeName(item.jobId), name),
    );
    await _keepAlive.begin('Downloading ${doc.title}');
    try {
      await api.download(
        item.jobId,
        dest,
        cancel: a.cancel,
        onProgress: (done, total) {
          a.done = done;
          a.total = total;
          notifyListeners();
          final f = a.fraction;
          _keepAlive.update(
            'Downloading ${doc.title}${f == null ? '' : ' ${(f * 100).round()}%'}',
          );
        },
      );
      String? tlPath;
      var timelineHandled = false;
      try {
        final tl = await api.timelineJson(item.jobId);
        if (tl != null) {
          tlPath = '${dest.path}.timeline.json';
          await File(tlPath).writeAsString(tl);
        }
        timelineHandled = true; // saved, or confirmed 404
      } catch (_) {
        // Timeline is optional.
      }
      // The book's text, for the read-along view offline (optional).
      try {
        await writeTextSidecar(
          textSidecarPath(dest.path),
          await api.getTextChunks(doc.id),
        );
      } catch (_) {}
      // The book's pictures, for the read-along view offline (optional).
      try {
        final b = await api.getBookText(doc.id);
        await saveBookImages(_downloadApi(api), chunkStore, doc.id, b.images);
      } catch (_) {}
      // The cover, for showing the book offline (optional).
      try {
        final cover = await api.cover(doc.id);
        if (cover != null) await saveCover(doc.id, cover);
      } catch (_) {}
      downloads.removeWhere((d) => d.exportId == item.jobId);
      downloads.insert(
        0,
        Download(
          exportId: item.jobId,
          docId: doc.id,
          docTitle: doc.title,
          format: a.format,
          filename: name,
          path: dest.path,
          timelinePath: tlPath,
          sizeBytes: await dest.length(),
          downloadedAt: DateTime.now(),
        ),
      );
      await _save();
      active.remove(item.jobId);
      if (timelineHandled) {
        pendingDelivered.add(item.jobId);
        await _savePending();
        await flushDelivered();
      }
    } on TransferCancelled {
      active.remove(item.jobId);
    } catch (e) {
      a.status = ActiveStatus.failed;
      a.error = isOutOfSpace(e)
          ? storageFullText
          : e is ApiException && e.gone
          ? removedFromComputerText
          : e is ApiException
          ? 'Your computer returned an error (${e.status})'
          : e is TimeoutException
          ? 'Your computer stopped responding. Retry to resume.'
          : '$e';
      if (!isOutOfSpace(e)) app.noteTransportError(e);
    } finally {
      await _keepAlive.end(); // balances the begin above (ref-counted)
      notifyListeners();
    }
  }

  void cancel(String exportId) => active[exportId]?.cancel.cancel();

  void dismissFailed(String exportId) {
    if (active[exportId]?.status == ActiveStatus.failed) {
      active.remove(exportId);
      notifyListeners();
    }
  }

  @override
  void dispose() {
    _kaTimer?.cancel();
    app.removeListener(_onApp);
    for (final b in books.values) {
      b.removeListener(_onBook);
      b.dispose();
    }
    super.dispose();
  }

  Future<void> delete(Download d) async {
    downloads.removeWhere((x) => x.exportId == d.exportId);
    for (final path in [
      d.path,
      '${d.path}.part',
      if (d.timelinePath != null) d.timelinePath!,
      textSidecarPath(d.path),
    ]) {
      try {
        await File(path).delete();
      } catch (_) {}
    }
    try {
      final dir = Directory(p.dirname(d.path));
      if (await dir.exists() && (await dir.list().isEmpty)) await dir.delete();
    } catch (_) {}
    if (!hasDownloadFor(d.docId)) {
      try {
        await coverFile(d.docId).delete();
      } catch (_) {}
      if (!chunkStore.hasBook(d.docId)) await chunkStore.deleteImages(d.docId);
    }
    await _save();
    notifyListeners();
  }
}

/// The Android "Saving ..." notification text, numbers formatted like the
/// screen ("1,773 of 9,394 parts").
String keepAliveText(
  String title,
  ChunkProgress p, {
  bool storageFull = false,
}) => storageFull
    ? '$storageFullHeadline · $title'
    : 'Saving $title'
          '${p.total == 0 ? '' : ' · ${groupedInt(p.saved)} of ${groupedInt(p.total)} parts'}';
