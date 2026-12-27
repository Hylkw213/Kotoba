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
    library = PhoneLibrary(
      file: File(p.join(baseDir.path, 'phone_library.json')),
      seed: _onPhoneBefore,
    );
    unawaited(refreshBackgroundAllowed());
    app.addListener(_onApp);
    _onApp();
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

  /// The computer's books that were on this phone before it had a Library
  /// of its own: downloaded, partly saved, or listened to here.
  List<DocSummary> _onPhoneBefore() {
    final cached = decodeLibraryCache(app.desktopStore.cachedLibrary);
    final known = {for (final d in cached?.docs ?? const []) d.id: d};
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
    final wait = _tick - DateTime.now().difference(_notifiedAt);
    if (wait <= Duration.zero) {
      _notifyTimer?.cancel();
      _notifyTimer = null;
      _notifiedAt = DateTime.now();
      notifyListeners();
      return;
    }
    _notifyTimer ??= Timer(wait, () {
      _notifyTimer = null;
      _notifiedAt = DateTime.now();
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
        );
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
    unawaited(_askBackgroundOnce());
  }

  /// "Send to phone": [doc] goes in the Library with its text and whatever
  /// audio the computer has made of it so far. A book already coming in
  /// whole carries on as it was.
  Future<void> sendToPhone(DocSummary doc) async {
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
  Future<void> removeFromPhone(String docId) async {
    if (books.containsKey(docId)) await deleteBook(docId);
    for (final d in [...downloads.where((d) => d.docId == docId)]) {
      await delete(d);
    }
    for (final a in [...active.values.where((a) => a.docId == docId)]) {
      cancel(a.exportId);
      active.remove(a.exportId);
    }
    await library.remove(docId);
    notifyListeners();
  }

  /// The library as the computer just listed it: books saved on this
  /// phone in a voice the computer no longer uses for them are downloaded
  /// again in the new one (see [BookDownloader.voiceOnComputer]).
  Future<void> noteLibrary(List<DocSummary> docs) async {
    var any = false;
    for (final d in docs) {
      final b = books[d.id];
      if (b == null || _pausedBooks.contains(d.id)) continue;
      if (await b.voiceOnComputer(d.engineId, d.voiceId)) any = true;
    }
    if (any) {
      notifyListeners();
      unawaited(_askBackgroundOnce());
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
      unawaited(_askBackgroundOnce());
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
          if (books[d.id] == null) await chunkStore.deleteBook(d.id);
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
  Future<void> deleteBook(String docId) async {
    final b = books.remove(docId);
    _pausedBooks.remove(docId);
    if (b != null) {
      b.removeListener(_onBook);
      await b.stop(discard: true);
      b.dispose();
    }
    final a = app.api;
    if (b != null &&
        !b.isComplete &&
        b.queuedByPhone &&
        a != null &&
        app.isConnected) {
      unawaited(a.stopSynthesizeAll(docId).catchError((Object _) {}));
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
    }
  }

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
    final api = app.api;
    if (api == null ||
        active.containsKey(item.jobId) &&
            active[item.jobId]!.status == ActiveStatus.running) {
      return;
    }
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
    await _keepAlive.begin('Downloading ${doc.title}');
    // The system notification is redrawn at most every 2 s (each update is
    // a binder call and a redraw of the shade).
    var notifiedAt = DateTime.fromMillisecondsSinceEpoch(0);
    try {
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
      // Its translation, for reading them side by side offline (optional).
      try {
        await writeReference(
          textSidecarPath(dest.path),
          await api.getReferenceText(doc.id),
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
      // Removed from the phone while the last of it came in.
      if (a.cancelledByUser) {
        await _deleteFolder(dest.parent);
        throw TransferCancelled();
      }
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
          chapters: item.chapters,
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
      if (a.cancelledByUser) await _deletePartial(dest);
    } catch (e) {
      a.status = ActiveStatus.failed;
      final full = isOutOfSpace(e), gone = e is ApiException && e.gone;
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
    var emptyTries = 0;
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

  /// True once the computer is in reach, false after [fileWait] without it.
  Future<bool> _connectedAgain(CancelToken cancel) async {
    if (app.isConnected) return true;
    final c = Completer<bool>();
    void look() {
      if (app.isConnected && !c.isCompleted) c.complete(true);
    }

    app.addListener(look);
    final off = cancel.listen(() {
      if (!c.isCompleted) c.completeError(TransferCancelled());
    });
    final t = Timer(fileWait, () {
      if (!c.isCompleted) c.complete(false);
    });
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
    if (a == null) return;
    a.cancelledByUser = true;
    a.cancel.cancel();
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

  void dismissFailed(String exportId) {
    if (active[exportId]?.status == ActiveStatus.failed) {
      active.remove(exportId);
      notifyListeners();
    }
  }

  @override
  void dispose() {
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
