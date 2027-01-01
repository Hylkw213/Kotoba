import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:flutter/widgets.dart' hide KeepAlive;
import 'package:path/path.dart' as p;
import 'package:shared_preferences/shared_preferences.dart';

import '../logic/download_text.dart';
import '../logic/library_cache.dart';
import '../platform.dart';
import '../protocol/book_text_loader.dart';
import '../protocol/download_api.dart';
import '../protocol/kotoba_api.dart';
import '../protocol/models.dart';
import '../player/learning_model.dart';
import '../player/text_source.dart';
import '../storage/chunk_store.dart';
import '../storage/download.dart';
import 'app_state.dart';
import 'local_books.dart';
import 'phone_collections.dart';
import 'phone_library.dart';
import 'text_library.dart';
import 'transfer_slots.dart';
import 'chunk_downloader.dart';

enum ActiveStatus { running, failed }

class ActiveDownload {
  ActiveDownload(
    this.exportId,
    this.docId,
    this.docTitle,
    this.format, {
    this.chapters,
  });
  final String exportId;
  final String docId;
  final String docTitle;
  final String format;

  /// "Chapters 3-4"; null: the whole book.
  final String? chapters;
  int done = 0;
  int? total;
  ActiveStatus status = ActiveStatus.running;

  /// What went wrong, in words a person can act on.
  String? error;

  /// The raw error behind [error] (shown under "Details"), when useful.
  String? errorDetails;

  /// It failed because the computer no longer has the export (410 Gone:
  /// deleted, or delivered and removed): trying again can never work.
  bool gone = false;
  final CancelToken cancel = CancelToken();

  /// The user stopped it (not a failure).
  bool cancelledByUser = false;
  Future<void> Function()? _restart;

  /// Where the file goes (its `.part` next to it).
  File? _dest;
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
    DateTime Function()? now,
  }) : _now = now ?? DateTime.now,
       _keepAlive = keepAlive ?? NoopKeepAlive(),
       _background = background ?? NoopBackgroundAllowance(),
       _downloadApi = downloadApi ?? KotobaDownloadApi.new,
       chunkStore = ChunkStore(baseDir) {
    _load();
    _loadBooks();
    final phoneLibrary = File(p.join(baseDir.path, 'phone_library.json'));
    // Before [library], which writes that file without the computer's
    // collections.
    collections = PhoneCollections(
      file: File(p.join(baseDir.path, 'phone_collections.json')),
      takeOver: () {
        String? library;
        try {
          library = phoneLibrary.readAsStringSync();
        } catch (_) {} // the computer's listing alone, then
        return collectionsInCache(app.desktopStore.cachedLibrary, library);
      },
    );
    library = PhoneLibrary(file: phoneLibrary, seed: _onPhoneBefore);
    unawaited(refreshBackgroundAllowed());
    unawaited(_sweepFiles());
    app.addListener(_onApp);
    _onApp();
  }

  /// A file that was coming in when the app was closed goes on from its
  /// `.part` when the computer offers it again. One that nobody offers any
  /// more (deleted there meanwhile) would take its space for good, seen
  /// nowhere: gone after this long.
  static const _staleFile = Duration(days: 7);

  Future<void> _sweepFiles() async {
    try {
      final dir = Directory(p.join(baseDir.path, 'downloads'));
      if (!await dir.exists()) return;
      final known = {
        for (final d in downloads) p.canonicalize(p.dirname(d.path)),
      };
      final now = _now();
      await for (final d in dir.list()) {
        if (d is! Directory || known.contains(p.canonicalize(d.path))) continue;
        var newest = DateTime.fromMillisecondsSinceEpoch(0);
        await for (final f in d.list()) {
          final at = (await f.stat()).modified;
          if (at.isAfter(newest)) newest = at;
        }
        if (now.difference(newest) < _staleFile) continue;
        if (active.values.any(
          (a) => a._dest != null && p.equals(a._dest!.parent.path, d.path),
        )) {
          continue;
        }
        await _deleteFolder(d);
      }
    } catch (_) {} // the next start tries again
  }

  /// Shown when the desktop no longer has the export (410 Gone).
  static const removedFromComputerText =
      'Removed from your computer — prepare it again';

  /// Shown when a file download stopped for any other reason; the `.part`
  /// file stays, so Retry continues where it stopped.
  static const downloadStoppedText =
      'Download stopped. Tap Retry to continue from where it stopped.';

  final SharedPreferences _prefs;
  final Directory baseDir;
  final AppState app;
  final KeepAlive _keepAlive;
  final BackgroundAllowance _background;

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

  /// Opens Android's settings for it (Settings row / Downloads hint).
  Future<void> requestBackgroundAllowance() async {
    await _background.request();
    await refreshBackgroundAllowed();
  }

  /// Re-checks the allowance when the app comes back (the user may have
  /// changed it in Android's settings).
  void attachLifecycle() => WidgetsBinding.instance.addObserver(this);

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    collections.save();
    if (state == AppLifecycleState.resumed) {
      unawaited(refreshBackgroundAllowed());
    }
  }

  final DownloadApi Function(KotobaApi api) _downloadApi;
  final DateTime Function() _now;

  /// The phone's chunk-by-chunk copies of books (see [startBook]).
  final ChunkStore chunkStore;

  /// The text of every book in the library, for the phone voice.
  late final texts = TextLibrary(baseDir: baseDir, api: _connectedApi);

  /// The books this phone read by itself.
  late final local = LocalBooks(baseDir: baseDir);

  /// The computer's books that are on this phone: with [local], the
  /// Library (#344).
  late final PhoneLibrary library;

  /// The phone's own collections of any of those books.
  late final PhoneCollections collections;

  /// The computer's books that were on this phone before it had a Library
  /// of its own: downloaded, partly saved, or listened to here.
  List<DocSummary> _onPhoneBefore() {
    final cached = decodeLibraryCache(app.desktopStore.cachedLibrary);
    final known = {for (final d in cached ?? const <DocSummary>[]) d.id: d};
    final titles = <String, String>{
      for (final d in downloads) d.docId: d.docTitle,
      for (final b in books.values) b.docId: b.title,
    };
    // Streamed or read with the phone voice: a saved place in the book.
    const pos = 'player.pos.stream-';
    for (final k in _prefs.getKeys()) {
      if (!k.startsWith(pos)) continue;
      final id = k.substring(pos.length);
      if (LocalBooks.owns(id)) continue;
      try {
        final j = jsonDecode(_prefs.getString(k)!) as Map<String, dynamic>;
        if ((j['ms'] as num? ?? 0) <= 0 && j['sid'] == null) continue;
      } catch (_) {
        continue;
      }
      titles.putIfAbsent(
        id,
        () => texts.doc(id)?.title ?? known[id]?.title ?? '',
      );
    }
    // Without a saved description it gets the computer's at the next
    // connection (PhoneLibrary.refresh); until then a plain title.
    return [
      for (final MapEntry(key: id, value: title) in titles.entries)
        known[id] ??
            texts.doc(id) ??
            docsOnPhone([
              (
                id: id,
                title: title.isEmpty ? 'A book from your computer' : title,
              ),
            ]).single,
    ];
  }

  DownloadApi? _connectedApi() {
    final a = app.api;
    return a == null || !app.isConnected ? null : _downloadApi(a);
  }

  static const _key = 'download_index';
  static const _booksKey = 'chunk_books';
  static const _pendingKey = 'pending_delivered';

  /// Export ids saved on the phone whose `delivered` call has not succeeded yet.
  final Set<String> pendingDelivered = {};
  bool _flushing = false;
  bool _wasConnected = false;

  /// At most this many books download to the phone at once; the rest
  /// wait in line ("Queued" in Downloads). Twenty at once over the phone's
  /// six connections timed every request out and nothing came through.
  static const maxDownloading = 4;
  final transferSlots = TransferSlots(max: maxDownloading);

  final List<Download> downloads = [];
  final Map<String, ActiveDownload> active = {};

  /// Fires only when WHICH books are on this phone changes (a file or a
  /// book added or deleted, a book's first part saved, a book complete,
  /// paused or resumed), not on every saved part or progress tick: the
  /// Library listens to this, not to the manager itself.
  Listenable get phoneBooks => _phoneBooks;
  final _phoneBooks = _Pulse();
  String _phoneSig = '';

  /// Fires when the Downloads list's shape changes: which rows there are
  /// and in which section (a book's status, a file download starting,
  /// failing or ending), not on progress ticks. Rows that show progress
  /// listen to their own source.
  Listenable get layout => _layout;
  final _layout = _Pulse();
  String _layoutSig = '';

  void _checkPhoneBooks() {
    final sig = [
      for (final d in downloads) d.exportId,
      for (final b in books.values)
        '${b.docId}:${b.hasPlayable}:${b.isComplete}:'
            '${_pausedBooks.contains(b.docId)}',
    ].join('|');
    if (sig != _phoneSig) {
      _phoneSig = sig;
      _phoneBooks.pulse();
    }
    final layout = [
      sig,
      backgroundAllowed,
      for (final b in books.values) b.status.name,
      for (final a in active.values) '${a.exportId}:${a.status.name}',
    ].join('|');
    if (layout != _layoutSig) {
      _layoutSig = layout;
      _layout.pulse();
    }
  }

  /// Progress ticks (saved parts, file download bytes) are passed on at
  /// most [_tick] apart; the last one always goes out.
  static const _tick = Duration(milliseconds: 250);
  DateTime _notifiedAt = DateTime.fromMillisecondsSinceEpoch(0);
  Timer? _notifyTimer;

  void _notifySoon() {
    var wait = _tick - _now().difference(_notifiedAt);
    if (wait > _tick) wait = _tick; // the clock was set back
    if (wait <= Duration.zero) {
      _notifyTimer?.cancel();
      _notifyTimer = null;
      _notifiedAt = _now();
      notifyListeners();
      return;
    }
    _notifyTimer ??= Timer(wait, () {
      _notifyTimer = null;
      _notifiedAt = _now();
      notifyListeners();
    });
  }

  @override
  void notifyListeners() {
    _checkPhoneBooks();
    super.notifyListeners();
  }

  void _load() {
    pendingDelivered.addAll(_prefs.getStringList(_pendingKey) ?? const []);
    _pendingExtras.addAll(_prefs.getStringList(_extrasKey) ?? const []);
    _pendingStops.addAll(_prefs.getStringList(_stopsKey) ?? const []);
    for (final id in _prefs.getStringList(_refusedKey) ?? const <String>[]) {
      _refused[id] = DateTime.now();
    }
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

  Future<void> _savePending() async {
    await _prefs.setStringList(_pendingKey, pendingDelivered.toList());
    await _prefs.setStringList(_extrasKey, _pendingExtras.toList());
    await _prefs.setStringList(_stopsKey, _pendingStops.toList());
  }

  Future<void> _saveRefused() =>
      _prefs.setStringList(_refusedKey, _refused.keys.toList());

  /// Files saved without (all of) what goes with them: the connection went
  /// right after the file.
  final Set<String> _pendingExtras = {};

  /// How soon the rest of a file is asked for again when the computer could
  /// not give it while it stayed in reach (Kotoba on it was starting again).
  @visibleForTesting
  Duration extrasRetry = const Duration(minutes: 1);
  static const _extrasKey = 'pending_extras';

  /// What goes with an audio file: its timeline (the path is returned), and
  /// for showing the book offline its text, translation, pictures and cover.
  /// False when some of it has to be asked for again: the connection went,
  /// or the computer couldn't say whether there is a timeline. Throws
  /// [TransferCancelled] as soon as [cancel] is.
  Future<(String?, bool)> _fetchExtras(
    KotobaApi api,
    String exportId,
    String docId,
    File audio, {
    CancelToken? cancel,
  }) async {
    String? timeline;
    var all = true;
    Future<void> extra(
      Future<void> Function() fetch, {
      bool needed = false,
    }) async {
      if (!all) return;
      final f = fetch();
      try {
        await _whileConnected(f, cancel);
      } on TransferCancelled {
        // It still ends by itself, and may leave a picture then.
        f.whenComplete(() => _dropUnused(docId)).ignore();
        rethrow;
      } on ApiException catch (e) {
        // 502: Kotoba on the computer is starting again; it has them later.
        if (e.unauthorized || e.status == 502 || needed && e.status >= 500) {
          all = false;
        }
      } on FileSystemException {
        // The phone is full: the file itself is here.
      } on FormatException {
        // An answer this app can't read.
      } on Error {
        // The same: a retry gets that answer again.
      } catch (_) {
        all = false; // offline: the others would only wait for nothing
      }
    }

    final text = textSidecarPath(audio.path);
    await extra(() async {
      final tl = await api.timelineJson(exportId);
      if (tl == null) return; // none
      final path = '${audio.path}.timeline.json';
      await File(path).writeAsString(tl);
      timeline = path;
    }, needed: true);
    await extra(
      () async => writeTextSidecar(text, await api.getTextChunks(docId)),
    );
    await extra(
      () async => writeReference(text, await api.getReferenceText(docId)),
    );
    await extra(() async {
      final b = await api.getBookText(docId);
      await saveBookImages(_downloadApi(api), chunkStore, docId, b.images);
    });
    await extra(() async {
      final cover = await api.cover(docId);
      if (cover != null) await saveCover(docId, cover);
    });
    return (timeline, all);
  }

  /// [f], or a [SocketException] once the computer is out of reach: over a
  /// connection that died silently the answer never comes.
  Future<T> _whileConnected<T>(Future<T> f, CancelToken? cancel) async {
    f.ignore();
    final lost = Completer<T>();
    void look() {
      if (!app.isConnected && !lost.isCompleted) {
        lost.completeError(const SocketException('lost the computer'));
      }
    }

    app.addListener(look);
    final off = cancel?.listen(() {
      if (!lost.isCompleted) lost.completeError(TransferCancelled());
    });
    try {
      look();
      return await Future.any([f, lost.future]);
    } finally {
      off?.call();
      app.removeListener(look);
    }
  }

  Future<void> _fetchPendingExtras() async {
    for (final id in [..._pendingExtras]) {
      final d = forExport(id), api = app.api;
      if (d == null) {
        _pendingExtras.remove(id);
        continue;
      }
      if (api == null || !app.isConnected) break;
      final (timeline, all) = await _fetchExtras(
        api,
        id,
        d.docId,
        File(d.path),
      );
      final i = downloads.indexWhere((x) => x.exportId == id);
      if (i < 0) {
        // Deleted meanwhile: what came in for it goes too.
        _pendingExtras.remove(id);
        if (!_runs.containsKey(id)) await _deleteFolder(File(d.path).parent);
        continue;
      }
      if (timeline != null) {
        downloads[i] = Download.fromJson({
          ...d.toJson(),
          'timeline_path': timeline,
        });
        await _save();
        notifyListeners();
      }
      if (all) {
        _pendingExtras.remove(id);
        pendingDelivered.add(id);
      }
    }
    await _savePending();
  }

  /// Books deleted here that this phone had put in the computer's queue,
  /// still to be taken out of it (once it is in reach).
  final Set<String> _pendingStops = {};
  static const _stopsKey = 'pending_stops';
  bool _stopping = false;

  Future<void> _flushStops() async {
    if (_stopping) return;
    _stopping = true;
    try {
      for (final id in [..._pendingStops]) {
        final a = app.api;
        if (a == null || !app.isConnected) return;
        if (!_pendingStops.contains(id)) continue; // wanted again meanwhile
        try {
          await a.stopSynthesizeAll(id);
        } on ApiException catch (e) {
          // Gone there, or an older desktop. Else the next connect tries again.
          if (e.status >= 500 || e.unauthorized) continue;
        } catch (_) {
          return; // offline again
        }
        _pendingStops.remove(id);
        // Downloaded again meanwhile, and this came after its own request:
        // it asks once more.
        books[id]?.connectionChanged();
        await _savePending();
      }
    } finally {
      _stopping = false;
    }
  }

  void _onApp() {
    final c = app.isConnected;
    if (c && !_wasConnected) {
      unawaited(flushDelivered());
      if (_pendingStops.isNotEmpty) unawaited(_flushStops());
    }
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

  /// Books whose files are being deleted. Kept, so closing the app halfway
  /// doesn't bring the book back: [_loadBooks] finishes it.
  final Set<String> _deletedBooks = {};
  static const _deletedKey = 'deleted_books';

  Future<void> _noteDeleted(String docId, {required bool done}) async {
    done ? _deletedBooks.remove(docId) : _deletedBooks.add(docId);
    await _prefs.setStringList(_deletedKey, _deletedBooks.toList());
  }

  void _loadBooks() {
    _deletedBooks.addAll(_prefs.getStringList(_deletedKey) ?? const []);
    for (final id in [..._deletedBooks]) {
      unawaited(_whileDeleting(id, () => _deleteFiles(id)));
    }
    final raw = _prefs.getString(_booksKey);
    if (raw == null) return;
    try {
      for (final j in jsonDecode(raw) as List) {
        final m = j as Map<String, dynamic>;
        final id = m['doc_id'] as String;
        if (_deletedBooks.contains(id)) continue;
        if (m['paused'] == true) _pausedBooks.add(id);
        _attach(
          id,
          m['title'] as String? ?? '',
          start: m['paused'] != true,
          prepare: m['prepare'] != false,
          queuedByPhone: m['queued_by_phone'] == true,
          textVersion: (m['text_version'] as num?)?.toInt(),
          requestedAt: DateTime.tryParse(m['requested_at'] as String? ?? ''),
          // Saved before these were kept: its chunk list on the phone
          // means the computer got the request.
          reached: m.containsKey('requested_at')
              ? m['reached'] == true
              : _hasChunkList(id),
        ).goneFromComputer = m['gone'] == true;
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
          if (b.queuedByPhone) 'queued_by_phone': true,
          if (b.goneFromComputer) 'gone': true,
          if (!b.prepare) 'prepare': false,
          'requested_at': b.requestedAt.toUtc().toIso8601String(),
          if (b.reached) 'reached': true,
          'text_version': ?b.textVersion,
        },
    ]),
  );

  bool _hasChunkList(String docId) {
    try {
      return File(
        p.join(chunkStore.bookDir(docId).path, 'book.json'),
      ).existsSync();
    } catch (_) {
      return false;
    }
  }

  BookDownloader _attach(
    String docId,
    String title, {
    bool start = true,
    bool prepare = true,
    bool queuedByPhone = false,
    DateTime? requestedAt,
    bool reached = false,
    int? textVersion,
  }) {
    late final BookDownloader b;
    b = BookDownloader(
      docId: docId,
      title: title,
      store: chunkStore,
      api: _connectedApi,
      saveCover: (bytes) => saveCover(docId, bytes),
      onTransportError: app.noteTransportError,
      queuedByPhone: queuedByPhone,
      prepare: prepare,
      // Sent with what the computer had: all of it is here now.
      onSentAll: () {
        if (identical(books[docId], b)) unawaited(pauseBook(docId));
      },
      onQueuedByPhone: () => unawaited(_saveBooks()),
      textVersion: textVersion,
      onTextVersion: () => unawaited(_saveBooks()),
      requestedAt: requestedAt,
      reached: reached,
      onRequest: () => unawaited(_saveBooks()),
      // A request the computer never got in time is dropped: the download
      // and what it saved stay, paused (resuming asks again).
      onStale: () {
        if (identical(books[docId], b)) unawaited(pauseBook(docId));
      },
      onNewVoice: () => onNewVoice?.call(docId),
      savedText: texts.current,
      now: _now,
      slots: transferSlots,
      // One request at a time per book: [maxDownloading] books then use
      // 4 of the phone's 6 connections to the desktop, leaving room for
      // playback and the rest of the app.
      concurrency: 1,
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
    _notifySoon();
  }

  /// Keeps the foreground service up while any book is being saved (or the
  /// computer is still preparing parts of it and we are connected).
  void _syncKeepAlive() {
    final active = books.values.where((b) => b.holdsConnection).toList();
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
        final now = books.values.where((b) => b.holdsConnection).toList();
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
  ///
  /// With [prepare] false ("Send to phone") only the parts the computer
  /// has already made come; it isn't asked for the rest, which the phone
  /// voice reads. The download then stops by itself ([sentAll]).
  Future<void> startBook(DocSummary doc, {bool prepare = true}) async {
    // Just deleted: its folder has to be gone first, or what comes in now
    // goes with it.
    while (_deleting[doc.id] != null) {
      await _deleting[doc.id];
    }
    if (_pendingStops.remove(doc.id)) unawaited(_savePending());
    unawaited(library.add(doc));
    // At once, also for a book that waits its turn to download.
    if (doc.textVersion != null) unawaited(texts.fetch(doc));
    final have = books[doc.id];
    _pausedBooks.remove(doc.id);
    if (have != null) {
      // Sending again doesn't take back a request for the whole book.
      have.prepare = have.prepare || prepare;
      have.resume();
    } else {
      _attach(doc.id, doc.title, prepare: prepare);
    }
    await _saveBooks();
    notifyListeners();
    unawaited(refreshBackgroundAllowed());
  }

  /// "Send to phone": [doc] goes in the Library with its text and whatever
  /// audio the computer has made of it so far. A book already coming in
  /// whole carries on as it was.
  Future<void> sendToPhone(DocSummary doc) async {
    // Being removed right now, which also takes it out of the Library.
    while (_deleting[doc.id] != null) {
      await _deleting[doc.id];
    }
    await library.add(doc);
    unawaited(texts.fetch(doc));
    final b = books[doc.id];
    if (b != null && (b.isComplete || (b.prepare && !isPaused(doc.id)))) {
      return;
    }
    if (bookFile(doc.id) != null) return;
    // No voice yet: nothing made, the phone voice reads it all.
    if (doc.engineId == null || doc.voiceId == null) return;
    await startBook(doc, prepare: false);
  }

  /// Whether [docId] was sent with what the computer had and has all of
  /// that now: it waits, paused, without asking for the rest.
  bool sentAll(String docId) {
    final b = books[docId];
    return b != null && !b.prepare && !b.isComplete && isPaused(docId);
  }

  /// "Remove from this phone": everything of [docId] on the phone goes
  /// (files, saved parts) and it leaves the Library. The computer's copy
  /// stays as it is.
  Future<void> removeFromPhone(String docId) =>
      _whileDeleting(docId, () => _removeFromPhone(docId));

  /// Deletions under way, by doc id ([startBook] waits for them).
  final Map<String, Future<void>> _deleting = {};

  Future<void> _whileDeleting(String docId, Future<void> Function() f) async {
    final done = Completer<void>();
    final before = _deleting[docId];
    _deleting[docId] = done.future;
    try {
      await before;
      await f();
    } finally {
      if (identical(_deleting[docId], done.future)) {
        unawaited(_deleting.remove(docId));
      }
      done.complete();
    }
  }

  Future<void> _removeFromPhone(String docId) async {
    // First, so it is gone from there too when the app is closed halfway.
    await library.remove(docId);
    if (books.containsKey(docId)) await _deleteBook(docId);
    for (final d in [...downloads.where((d) => d.docId == docId)]) {
      await delete(d);
    }
    for (final a in [...active.values.where((a) => a.docId == docId)]) {
      cancel(a.exportId);
      active.remove(a.exportId);
    }
    notifyListeners();
  }

  /// The library as the computer just listed it: books saved on this
  /// phone in a voice the computer no longer uses for them are downloaded
  /// again in the new one (see [BookDownloader.voiceOnComputer]).
  Future<void> noteLibrary(List<DocSummary> docs) async {
    var any = false;
    for (final d in docs) {
      final b = books[d.id];
      if (b == null) continue;
      if (b.goneFromComputer && d.isReady) {
        // Its deletion was undone.
        b.goneFromComputer = false;
        _pausedBooks.remove(d.id);
        b.resume();
        await _saveBooks();
        any = true;
        continue;
      }
      if (_pausedBooks.contains(d.id)) continue;
      if (await b.voiceOnComputer(d.engineId, d.voiceId) ||
          await b.textOnComputer(d) ||
          await b.missingOnComputer(d)) {
        any = true;
      }
    }
    if (any) {
      notifyListeners();
      unawaited(refreshBackgroundAllowed());
    }
    await library.refresh(docs);
    await _refreshTexts(docs);
    await texts.sync(docs, keep: library.contains);
  }

  /// A book's saved audio was replaced by that of another voice.
  void Function(String docId)? onNewVoice;

  /// The computer has [doc] in another voice now, at the phone's request.
  Future<void> noteVoice(DocSummary doc) async {
    final b = books[doc.id];
    if (b == null) return;
    if (_pausedBooks.contains(doc.id)) {
      // Asking for another voice is asking for the rest of the book.
      if (!b.isComplete) return resumeBook(doc.id);
      _pausedBooks.remove(doc.id);
      await _saveBooks();
    }
    b.connectionChanged(); // look now, not at the next poll
    if (await b.voiceOnComputer(doc.engineId, doc.voiceId)) {
      notifyListeners();
      unawaited(refreshBackgroundAllowed());
    }
  }

  bool _refreshing = false;

  /// Fetches the text of saved books again when the computer has a newer
  /// extraction of it, or the copy is from before the phone kept italics and
  /// bold. One at a time, and only the text: the audio stays.
  Future<void> _refreshTexts(List<DocSummary> docs) async {
    if (_refreshing) return;
    _refreshing = true;
    try {
      for (final d in docs) {
        final b = books[d.id], now = d.textVersion;
        if (b != null && b.isComplete && d.isReady) {
          await b.fetchMissingText(d);
        }
        if (b == null || now == null || now == b.textVersion) continue;
        if (!d.isReady || !b.hasText) continue;
        // Its download is on it, or will be when it is resumed: the text
        // goes with the parts. (Calling a paused one's text up to date hid
        // from it that its parts had changed.)
        if (!b.isComplete &&
            (b.textVersion != null || !_pausedBooks.contains(d.id))) {
          continue;
        }
        final api = app.api;
        if (api == null || !app.isConnected) return;
        final a = _downloadApi(api);
        final text = await BookTextLoader(
          api: () => a,
          docId: d.id,
          cachePath: chunkStore.bookTextPath(d.id),
          savedChunks: () => readTextSidecar(chunkStore.textChunksPath(d.id)),
          version: now,
        ).load();
        if (!identical(books[d.id], b)) {
          // Deleted meanwhile: don't leave its folder behind.
          if (books[d.id] == null) {
            await chunkStore.deleteBook(
              d.id,
              keepImages: downloads.any((x) => x.docId == d.id),
            );
          }
          continue;
        }
        if (text?.version != now) continue; // the next listing tries again
        try {
          await saveBookImages(a, chunkStore, d.id, text!.images);
          b.noteTextVersion(now);
        } catch (_) {}
      }
    } finally {
      _refreshing = false;
    }
  }

  Future<void> pauseBook(String docId) async {
    _pausedBooks.add(docId);
    books[docId]?.pause();
    await _saveBooks();
    notifyListeners();
  }

  /// Carries on with a paused download. One that was sent with what the
  /// computer had ([sentAll]) now asks for the rest of the book too.
  Future<void> resumeBook(String docId) async {
    _pausedBooks.remove(docId);
    books[docId]?.prepare = true;
    books[docId]?.resume();
    await _saveBooks();
    notifyListeners();
  }

  /// Removes the book's chunk copy from the phone. A book that was still
  /// coming is also taken out of the computer's queue, but only when this
  /// phone's download put it there (a book the desktop user queued stays),
  /// best effort: offline or an older desktop just leaves it.
  ///
  /// The download is stopped first and waited for, so a part still being
  /// fetched can't land after the folder is gone (which brought the book
  /// back), and its `synthesis/all` can't re-queue the book after the undo.
  Future<void> deleteBook(String docId) =>
      _whileDeleting(docId, () => _deleteBook(docId));

  Future<void> _deleteBook(String docId) async {
    final b = books.remove(docId);
    _pausedBooks.remove(docId);
    await _noteDeleted(docId, done: false);
    if (b != null) {
      b.removeListener(_onBook);
      await b.stop(discard: true);
      b.dispose();
    }
    final a = app.api;
    if (b != null && !b.isComplete && b.queuedByPhone && a != null) {
      _pendingStops.add(docId);
      await _savePending();
      unawaited(_flushStops());
    }
    await _deleteFiles(docId);
    _syncKeepAlive();
    notifyListeners();
  }

  Future<void> _deleteFiles(String docId) async {
    final file = downloads.any((d) => d.docId == docId);
    await chunkStore.deleteBook(docId, keepImages: file);
    if (!file) {
      try {
        await coverFile(docId).delete();
      } catch (_) {}
    }
    await _saveBooks();
    await _noteDeleted(docId, done: true);
  }

  /// Best-effort `delivered` calls for everything still pending.
  Future<void> flushDelivered() async {
    if (_flushing) return;
    _flushing = true;
    try {
      if (_pendingExtras.isNotEmpty) await _fetchPendingExtras();
      final tried = <String>{};
      // One can be added while another is being sent.
      while (true) {
        final id = pendingDelivered
            .where((i) => !tried.contains(i))
            .firstOrNull;
        if (id == null) break;
        tried.add(id);
        final api = app.api;
        if (api == null || !app.isConnected) break;
        try {
          await api.markDelivered(id);
          pendingDelivered.remove(id);
          await _savePending();
        } on ApiException catch (e) {
          if (e.unauthorized) app.noteTransportError(e);
          if (e.notFound) {
            // Deleted there, or of a computer paired before.
            pendingDelivered.remove(id);
            await _savePending();
          }
          // 501 (older desktop) / 5xx: keep it for the next connect.
        } catch (_) {
          break; // offline: retry on next connect
        }
      }
    } finally {
      _flushing = false;
      _retryExtras();
    }
  }

  Timer? _extrasTimer;
  int _extrasTries = 0;

  /// What the computer couldn't give while it stayed in reach is asked for
  /// again by itself, less often each time; else at the next connection.
  void _retryExtras() {
    _extrasTimer?.cancel();
    _extrasTimer = null;
    if (_pendingExtras.isEmpty) _extrasTries = 0;
    if (_disposed || _pendingExtras.isEmpty || !app.isConnected) return;
    _extrasTimer = Timer(
      extrasRetry * (1 << _extrasTries.clamp(0, 6)),
      () => unawaited(flushDelivered()),
    );
    _extrasTries++;
  }

  bool _disposed = false;

  Download? forExport(String exportId) {
    for (final d in downloads) {
      if (d.exportId == exportId) return d;
    }
    return null;
  }

  /// The newest file of the whole book, if any.
  Download? bookFile(String docId) =>
      downloads.where((d) => d.docId == docId && d.isWhole).firstOrNull;

  /// The newest file with some of the book's chapters, if any.
  Download? chaptersFile(String docId) =>
      downloads.where((d) => d.docId == docId && !d.isWhole).firstOrNull;

  /// Total size of everything saved on this phone: audiobook files plus
  /// chunk-by-chunk books.
  int get totalBytes =>
      downloads.fold(0, (a, d) => a + d.sizeBytes) +
      books.values.fold(0, (a, b) => a + b.bytesOnPhone);

  /// Bytes on the phone for one book: its files plus its saved parts.
  int bytesFor(String docId) =>
      downloads
          .where((d) => d.docId == docId)
          .fold(0, (a, d) => a + d.sizeBytes) +
      (books[docId]?.bytesOnPhone ?? 0);

  bool hasDownloadFor(String docId) =>
      downloads.any((d) => d.docId == docId) || books.containsKey(docId);

  /// The cover is stored next to the audio so it shows offline.
  File coverFile(String docId) => LocalBooks.owns(docId)
      ? local.coverFile(docId)
      : File(p.join(baseDir.path, 'covers', '${safeName(docId)}.img'));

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

  /// [safeName] for a file: Android takes at most 255 characters, and what
  /// goes with the audio is named after it (".chunks.json.learning.json").
  static String fileName(String s) {
    final name = safeName(s), ext = p.extension(name);
    const most = 150;
    if (name.length <= most || ext.length > 10) {
      return name.length <= most ? name : name.substring(0, most);
    }
    return '${name.substring(0, most - ext.length).trim()}$ext';
  }

  /// Starts (or resumes) downloading [item] of [doc]. Returns when finished.
  Future<void> start(DocSummary doc, ExportItem item) async {
    final id = item.jobId;
    if (app.api == null) return;
    final before = _runs[id];
    if (before != null) {
      final a = active[id];
      if (a != null && !a.cancelledByUser) return; // it is coming
      // Stopped just now: that one's files go first, or they take the new
      // one's with them.
      accept(id);
      await before;
      if (_runs.containsKey(id) || refused.contains(id)) return;
    }
    accept(id);
    final done = Completer<void>();
    _runs[id] = done.future;
    try {
      await _start(doc, item);
    } finally {
      unawaited(_runs.remove(id));
      done.complete();
    }
  }

  /// The file downloads under way, by export id, also one that was stopped
  /// and is still ending.
  final Map<String, Future<void>> _runs = {};

  Future<void> _start(DocSummary doc, ExportItem item) async {
    final api = app.api;
    if (api == null) return;
    unawaited(library.add(doc));
    final a = ActiveDownload(
      item.jobId,
      doc.id,
      doc.title,
      item.format ?? 'm4b',
      chapters: item.chapters,
    );
    a._restart = () => start(doc, item);
    active[item.jobId] = a;
    notifyListeners();
    final name = fileName(item.filename ?? '${doc.title}.${a.format}');
    final dest = File(
      p.join(baseDir.path, 'downloads', safeName(item.jobId), name),
    );
    a._dest = dest;
    await _keepAlive.begin('Downloading ${doc.title}');
    // The system notification is redrawn at most every 2 s (each update is
    // a binder call and a redraw of the shade).
    var notifiedAt = DateTime.fromMillisecondsSinceEpoch(0);
    try {
      // The app was closed between the last byte and the list: the file is
      // whole, and asking for what comes after it says so.
      if (forExport(item.jobId) == null && await dest.exists()) {
        final part = File('${dest.path}.part');
        if (!await part.exists()) await dest.rename(part.path);
      }
      await _fetchFile(
        item.jobId,
        dest,
        a,
        onProgress: (done, total) {
          a.done = done;
          a.total = total;
          _notifySoon();
          final now = DateTime.now();
          if (now.difference(notifiedAt) < const Duration(seconds: 2)) return;
          notifiedAt = now;
          final f = a.fraction;
          _keepAlive.update(
            'Downloading ${doc.title}${f == null ? '' : ' ${(f * 100).round()}%'}',
          );
        },
      );
      final (tlPath, allHere) = await _fetchExtras(
        api,
        item.jobId,
        doc.id,
        dest,
        cancel: a.cancel,
      );
      final size = await dest.length();
      // Removed from the phone while the last of it came in.
      if (a.cancelledByUser) throw TransferCancelled();
      active.remove(item.jobId);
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
          sizeBytes: size,
          downloadedAt: DateTime.now(),
          chapters: item.chapters,
        ),
      );
      await _save();
      // The rest comes when the computer is back in reach; until then it
      // keeps its copy.
      (allHere ? pendingDelivered : _pendingExtras).add(item.jobId);
      await _savePending();
      await flushDelivered();
    } on TransferCancelled {
      active.remove(item.jobId);
      if (a.cancelledByUser) {
        if (forExport(item.jobId) == null) {
          await _deleteFolder(dest.parent);
          await _dropUnused(doc.id);
        } else {
          await _deletePartial(dest); // it is here already: keep that one
        }
      }
    } catch (e) {
      a.status = ActiveStatus.failed;
      // 404: its file is gone from the computer's disk.
      final full = isOutOfSpace(e),
          gone = e is ApiException && (e.gone || e.notFound);
      a.gone = gone;
      a.error = full
          ? storageFullText
          : gone
          ? removedFromComputerText
          : downloadStoppedText;
      a.errorDetails = full || gone ? null : '$e';
      if (!full) app.noteTransportError(e);
    } finally {
      await _keepAlive.end(); // balances the begin above (ref-counted)
      notifyListeners();
    }
  }

  /// How long a file download that lost the computer waits for it before it
  /// counts as stopped.
  @visibleForTesting
  Duration fileWait = const Duration(minutes: 10);

  /// Downloads a file; when the connection drops it goes on from where it
  /// was as soon as the computer is back. Gives up after three times in a
  /// row without a byte.
  Future<void> _fetchFile(
    String exportId,
    File dest,
    ActiveDownload a, {
    required ProgressCallback onProgress,
  }) async {
    var emptyTries = 0, refusals = 0;
    DateTime? downSince;
    while (true) {
      final before = a.done;
      try {
        final api = app.api;
        if (api == null) throw const SocketException('not paired');
        await api.download(
          exportId,
          dest,
          cancel: a.cancel,
          onProgress: onProgress,
        );
        return;
      } catch (e) {
        if (a.done > before) {
          downSince = null;
          refusals = 0;
        }
        // The computer is there, Kotoba on it isn't (it is starting again,
        // say): that passes.
        if (e is ApiException && e.status >= 500) {
          downSince ??= DateTime.now();
          if (DateTime.now().difference(downSince) >= fileWait) rethrow;
          // Kotoba is there, but can't give this file: the next one goes on.
          if (e.status == 500 && refusals >= 3) rethrow;
          await _pause(serverRetry * (1 << (refusals++).clamp(0, 3)), a.cancel);
          continue;
        }
        if (e is ApiException ||
            e is TransferCancelled ||
            e is FileSystemException) {
          rethrow;
        }
        emptyTries = a.done > before ? 0 : emptyTries + 1;
        if (emptyTries >= 3) rethrow;
        if (e is! TransferStalled) app.noteTransportError(e);
        if (!await _connectedAgain(a.cancel)) rethrow;
      }
    }
  }

  /// How soon a file is asked for again after the computer could not give
  /// it; longer each time.
  @visibleForTesting
  Duration serverRetry = const Duration(seconds: 2);

  Future<void> _pause(Duration d, CancelToken cancel) async {
    final c = Completer<void>();
    final t = Timer(d, c.complete);
    final off = cancel.listen(() {
      if (!c.isCompleted) c.completeError(TransferCancelled());
    });
    try {
      await c.future;
    } finally {
      t.cancel();
      off();
    }
  }

  /// True once the computer is in reach, false after [fileWait] without it,
  /// or at once when this phone is no longer paired with it.
  Future<bool> _connectedAgain(CancelToken cancel) async {
    if (app.isConnected) return true;
    final c = Completer<bool>();
    void look() {
      if (c.isCompleted) return;
      if (app.isConnected) {
        c.complete(true);
      } else if (!app.isPaired || app.status == ConnStatus.revoked) {
        c.complete(false);
      }
    }

    app.addListener(look);
    final off = cancel.listen(() {
      if (!c.isCompleted) c.completeError(TransferCancelled());
    });
    final t = Timer(fileWait, () {
      if (!c.isCompleted) c.complete(false);
    });
    look();
    try {
      return await c.future;
    } finally {
      t.cancel();
      off();
      app.removeListener(look);
    }
  }

  /// Stops a file download for good: its partial file and folder go too
  /// (see [start]).
  void cancel(String exportId) {
    final a = active[exportId];
    // Also one that isn't coming in yet: the computer may still offer it.
    if (a != null || forExport(exportId) == null) refuse(exportId);
    if (a == null) return;
    if (a.status == ActiveStatus.failed) {
      dismissFailed(exportId);
      return;
    }
    a.cancelledByUser = true;
    a.cancel.cancel();
  }

  /// Files the user stopped, dismissed or deleted while the computer still
  /// offers them: that doesn't bring one back, also not after a restart.
  /// Asking for it does ([start]), and so does sending it again from the
  /// computer: a refusal ends once the computer took the file off its list.
  Set<String> get refused => _refused.keys.toSet();
  final Map<String, DateTime> _refused = {}; // since when
  static const _refusedKey = 'refused_files';

  void refuse(String exportId) {
    _refused[exportId] = DateTime.now();
    unawaited(_saveRefused());
    notifyListeners();
  }

  /// Ends a refusal.
  void accept(String exportId) {
    if (_refused.remove(exportId) != null) unawaited(_saveRefused());
  }

  /// The computer was asked at [askedAt] what it has for this phone, and
  /// answered [offered]. It can take a moment to offer a file that is just
  /// made, so only a refusal from well before that ends.
  void noteOffered(Set<String> offered, DateTime askedAt) {
    for (final MapEntry(key: id, value: at) in [..._refused.entries]) {
      if (offered.contains(id)) continue;
      if (askedAt.difference(at) > const Duration(minutes: 1)) accept(id);
    }
  }

  /// Starts a failed file download again; it continues from its `.part`.
  Future<void> retry(String exportId) async {
    final a = active[exportId];
    final again = a?._restart;
    if (a == null || a.status != ActiveStatus.failed || again == null) return;
    active.remove(exportId);
    await again();
  }

  Future<void> _deleteFolder(Directory dir) async {
    try {
      await dir.delete(recursive: true);
    } catch (_) {}
  }

  Future<void> _deletePartial(File dest) async {
    try {
      await File('${dest.path}.part').delete();
    } catch (_) {}
    try {
      final dir = dest.parent;
      if (await dir.exists() && await dir.list().isEmpty) await dir.delete();
    } catch (_) {}
  }

  /// Takes a failed file off the list. Its `.part` goes too, unless
  /// [keepPart]: then another try carries on from it.
  void dismissFailed(String exportId, {bool keepPart = false}) {
    final a = active[exportId];
    if (a == null || a.status != ActiveStatus.failed) return;
    active.remove(exportId);
    final dest = a._dest;
    if (!keepPart && dest != null) unawaited(_deletePartial(dest));
    notifyListeners();
  }

  @override
  void dispose() {
    _disposed = true;
    _extrasTimer?.cancel();
    _kaTimer?.cancel();
    _notifyTimer?.cancel();
    _phoneBooks.dispose();
    _layout.dispose();
    texts.dispose();
    local.dispose();
    app.removeListener(_onApp);
    for (final b in books.values) {
      b.removeListener(_onBook);
      b.dispose();
    }
    super.dispose();
  }

  Future<void> delete(Download d) async {
    // The computer hasn't heard it came, so it may offer it once more.
    if (pendingDelivered.contains(d.exportId) ||
        _pendingExtras.contains(d.exportId)) {
      refuse(d.exportId);
    }
    downloads.removeWhere((x) => x.exportId == d.exportId);
    for (final path in [
      d.path,
      '${d.path}.part',
      if (d.timelinePath != null) d.timelinePath!,
      textSidecarPath(d.path),
      learningSidecarPath(textSidecarPath(d.path)),
    ]) {
      try {
        await File(path).delete();
      } catch (_) {}
    }
    try {
      final dir = Directory(p.dirname(d.path));
      if (await dir.exists() && (await dir.list().isEmpty)) await dir.delete();
    } catch (_) {}
    await _dropPictures(d.docId);
    await _save();
    notifyListeners();
  }

  /// The cover and pictures of a book with nothing (more) on this phone.
  Future<void> _dropPictures(String docId) async {
    if (hasDownloadFor(docId)) return;
    try {
      await coverFile(docId).delete();
    } catch (_) {}
    if (!chunkStore.hasBook(docId)) await chunkStore.deleteImages(docId);
  }

  /// The same after a file that was stopped: a book still in the Library
  /// keeps them.
  Future<void> _dropUnused(String docId) async {
    if (library.contains(docId) || active.values.any((a) => a.docId == docId)) {
      return;
    }
    await _dropPictures(docId);
  }
}

class _Pulse extends ChangeNotifier {
  void pulse() => notifyListeners();
}

/// The Android "Saving ..." notification text, numbers formatted like the
/// screen ("Saving Native Nations · 19%").
String keepAliveText(
  String title,
  ChunkProgress p, {
  bool storageFull = false,
}) => storageFull
    ? '$storageFullHeadline · $title'
    : 'Saving $title'
          '${p.total == 0 ? '' : ' · ${percentLabel(p.fraction)}'}';
