import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/foundation.dart';

import '../logic/download_text.dart';
import '../player/learning_model.dart' show writeReference;
import '../player/text_source.dart' show writeTextSidecar;
import '../protocol/book_text.dart';
import '../protocol/download_api.dart';
import '../protocol/kotoba_api.dart' show TransferStalled;
import '../protocol/models.dart';
import '../protocol/text_models.dart';
import '../storage/chunk_store.dart';
import '../storage/json_file.dart';
import 'transfer_slots.dart';

enum BookDownloadStatus {
  /// Looking at the book on the computer.
  starting,

  /// Fetching parts the computer has finished.
  transferring,

  /// Parts are ready, but other books are downloading; starts when one of
  /// the [TransferSlots] frees up.
  queued,

  /// Has its turn and is getting the book's chunk list, text and pictures
  /// before parts come (one of the [TransferSlots] is in use meanwhile).
  settingUp,

  /// Everything ready is saved; the computer is still preparing the rest.
  waiting,

  /// No connection to the computer; continues by itself when it is back.
  offline,

  /// The phone has no space left; tries again by itself every so often.
  storageFull,

  /// Stopped by the user; saved parts stay.
  paused,

  /// Every part of the book is on the phone.
  complete,
}

/// Pulls one book's synthesized chunks from the desktop into a [ChunkStore],
/// every chunk as soon as the desktop has it, nearest the listener's position
/// first. Runs until the whole book is saved (or [pause]d); a lost connection
/// only puts it on hold. State lives in the store's files, so a fresh
/// instance (after an app restart) picks up exactly where this one left off.
class BookDownloader extends ChangeNotifier {
  BookDownloader({
    required this.docId,
    required this.title,
    required this.store,
    required this.api,
    this.saveCover,
    this.onTransportError,
    this.queuedByPhone = false,
    this.prepare = true,
    this.onSentAll,
    this.onQueuedByPhone,
    this.textVersion,
    this.onTextVersion,
    DateTime? requestedAt,
    this.reached = false,
    this.onRequest,
    this.onStale,
    this.onNewVoice,
    this.savedText,
    this.staleAfter = const Duration(hours: 24),
    this.poll = const Duration(seconds: 4),
    this.pollMax = const Duration(seconds: 60),
    this.retry = const Duration(seconds: 5),
    this.storageRetry = const Duration(seconds: 30),
    this.batch = 200,
    this.relook = const Duration(seconds: 15),
    this.concurrency = 2,
    this.slots,
    this.persistEvery = const Duration(seconds: 30),
    DateTime Function()? now,
  }) : _now = now ?? DateTime.now {
    this.requestedAt = requestedAt ?? _now();
  }

  final String docId;
  final String title;
  final ChunkStore store;

  /// The desktop api, or null when not connected. Looked up per cycle so a
  /// reconnect (new api object) is picked up.
  final DownloadApi? Function() api;

  /// Stores the book's cover for offline use (best effort).
  final Future<void> Function(Uint8List bytes)? saveCover;
  final void Function(Object error)? onTransportError;

  /// Whether this download put the book in the computer's queue (the
  /// computer said so). Only then does deleting the download take it out
  /// again: a book the desktop user queued stays queued.
  bool queuedByPhone;

  /// Whether the computer is asked to make the parts it hasn't made yet.
  /// False for a book sent to the phone as it is ("Send to phone", #344):
  /// the parts already made come, and then [onSentAll] is called; the phone
  /// voice reads the rest.
  bool prepare;

  /// With [prepare] off: every part the computer had made is saved.
  final void Function()? onSentAll;

  /// Called when [queuedByPhone] becomes true, so it can be saved.
  final void Function()? onQueuedByPhone;

  /// The [DocSummary.textVersion] of the saved book text (null: saved by an
  /// older app, or from an older desktop).
  int? textVersion;

  /// Called when [textVersion] changed, so it can be saved.
  final void Function()? onTextVersion;

  void noteTextVersion(int? v) {
    if (v == textVersion) return;
    textVersion = v;
    onTextVersion?.call();
  }

  /// Whether the book's text is on the phone (and nothing that goes with it
  /// is being saved now).
  bool get hasText => _textDone && !_extrasRunning;

  /// The book's text as the phone's [TextLibrary] has it (or gets it now),
  /// when that is the computer's current one: it is copied, not fetched twice.
  final Future<({String chunks, String book})?> Function(DocSummary doc)?
  savedText;

  /// When the phone asked for this download (started, resumed, restarted
  /// for a new voice).
  late DateTime requestedAt;

  /// Whether the computer got the request since [requestedAt].
  bool reached;

  /// Called when [requestedAt] or [reached] changed, so they can be saved.
  final void Function()? onRequest;

  /// A request the computer has not got within this long (the phone did
  /// not connect) is dropped: the loop ends without sending it and
  /// [onStale] is called (the manager pauses the download, keeping what it
  /// saved): sending it days later put old books back in the computer's
  /// queue. Once the computer got it, the download
  /// carries on however long it takes. A paused one is never dropped.
  final Duration staleAfter;
  final void Function()? onStale;
  bool _stale = false;

  /// How often to look for newly finished parts while waiting for the
  /// computer: [poll] at first, twice as long after each look that found
  /// nothing new, up to [pollMax]; back to [poll] once a part comes in.
  /// Every look asks for the whole book's durations list (seconds of the
  /// computer's time for a long book), and with every book downloading, ten
  /// waiting books looking every 4 s kept the computer too busy to send the
  /// books that had parts ready (a stress test: 60 of 400 requests were
  /// audio).
  final Duration poll;
  final Duration pollMax;
  int _quietLooks = 0;
  int _savedAtLastLook = -1;

  /// How long to wait before trying again after a connection problem.
  final Duration retry;

  /// How long to wait before trying again when the phone is full.
  final Duration storageRetry;

  /// Parts per request: the most one bundle request (`POST .../audio/bundle`)
  /// takes. With the desktop's part-by-part routes (older desktops), the
  /// parts fetched before the list is looked at again.
  final int batch;

  /// With bundles, how long parts already known to be ready keep coming
  /// before the computer's list is looked at again.
  final Duration relook;
  final int concurrency;

  /// Shared by every book: at most [TransferSlots.max] fetch at once.
  final TransferSlots? slots;

  /// The book's chunk list (book.json, large for a big book) is rewritten at
  /// most this often while parts arrive, and always on pause/stop/complete.
  /// Nothing needed offline is lost if the app dies in between: the chunk
  /// list is written when first fetched and the durations of saved parts are
  /// recovered from each part's own `.json`.
  final Duration persistEvery;

  /// How many not-yet-synthesized parts are kept requested on the computer.
  static const priorityWindow = 120;
  final DateTime Function() _now;

  BookDownloadStatus status = BookDownloadStatus.starting;
  ChunkProgress progress = const ChunkProgress(
    saved: 0,
    total: 0,
    bytes: 0,
    preparing: 0,
  );

  /// Parts the computer gave up on (they are not waited for).
  int failedParts = 0;

  /// The last problem, in words; null when all is well.
  String? error;

  final _speed = SpeedMeter();
  DateTime _lastBytesAt = DateTime.fromMillisecondsSinceEpoch(0);
  BookManifest? _manifest;
  Set<String>? _saved;
  final _failedIds = <String>{};
  int _bytes = 0;
  bool _running = false;
  int _timeouts = 0; // in a row
  bool _stopped = false;
  bool _discard = false; // being deleted: write nothing more
  Future<void> _extras = Future<void>.value();
  bool _extrasRunning = false; // the pictures and the cover
  int _extrasTries = 0; // in a row, that failed
  int _persistBusy = 0;
  bool _paused = false;
  bool _kicked = false; // `synthesis/all` sent on this connection
  DateTime _kickedAt = DateTime.fromMillisecondsSinceEpoch(0);
  bool _textDone = false;

  /// The text that came with the chunk list, for [_saveText] in the same
  /// look at the desktop (the same [DocSummary]): a later one asks again, as
  /// the book may have been extracted anew.
  (DocSummary, List<TextChunk>)? _textWithChunks;
  bool _picturesDone = false;
  int _texts = 0; // counts the texts the book had, for [_savePictures]
  Completer<void>? _wake;
  bool _dirty = false; // book.json / size cache behind the saved parts
  DateTime _persistedAt = DateTime.fromMillisecondsSinceEpoch(0);
  Future<void> _persisting = Future<void>.value();

  /// The audio already on the phone while the book comes in another voice:
  /// it stays, and plays, until the new voice is complete.
  _KeptAudio? _kept;

  /// The new voice has its own folder ([ChunkStore.replacementId]), which is
  /// what this download saves to; false: it saves to the book's own.
  bool _staged = false;
  String get _folder => _staged ? ChunkStore.replacementId(docId) : docId;

  /// The new voice was made from another text than the saved audio (the book
  /// was extracted again too), so it has its own copy of that.
  bool _ownText = false;
  String get _textFolder => _ownText ? _folder : docId;

  static bool _sameText(
    BookManifest a,
    BookManifest b, {
    bool orLonger = false,
  }) {
    final more = b.chunks.length - a.chunks.length;
    if (more < 0 || more > 0 && !orLonger) return false;
    for (var i = 0; i < a.chunks.length; i++) {
      if (!a.chunks[i].sameAudio(b.chunks[i])) return false;
    }
    return true;
  }

  /// Whether the book is being downloaded in a new voice while the old one
  /// is still on the phone ([progress] is then the new voice's).
  bool get replacing => _kept != null && !isComplete;

  /// The computer could not make some parts of the new voice, so the old one
  /// stays.
  bool get replacementFailed => replacing && _replacementFailed;
  bool _replacementFailed = false;

  /// The new voice is complete, and waits for the player to let go of the
  /// old one (see [takeNewVoice]).
  bool get newVoiceReady => _staged && isComplete;

  /// The voice coming in (or ready) beside the saved one: `engine/voice`.
  String? get newVoice {
    final d = _staged ? _manifest?.toDoc() ?? _lastDoc : null;
    return d == null ? null : '${d.engineId}/${d.voiceId}';
  }

  /// Puts a new voice that is ready in the place of the old one, once the
  /// player has closed the book.
  void takeNewVoice() {
    if (_stopped || !newVoiceReady) return;
    _promote();
    _notify();
  }

  /// Whether what comes in beside the saved audio is another voice, and not
  /// the same one for a text the computer read again.
  bool get replacingVoice {
    final d = _kept?.doc, next = newVoice;
    if (d == null) return false;
    // Only just started: what it is for.
    if (next == null) return !_forText;
    return next != '${d.engineId}/${d.voiceId}';
  }

  bool _forText = false; // started again by [textOnComputer]

  /// Called when a new voice took the place of the saved one.
  final void Function()? onNewVoice;

  /// Whether some of the book plays without the computer.
  bool get hasPlayable => _kept != null || progress.saved > 0;

  /// Everything the book takes on the phone, both voices included.
  int get bytesOnPhone => progress.bytes + (_staged ? (_kept?.bytes ?? 0) : 0);

  /// The chunks of the book as it plays from the phone, while it is being
  /// fetched; null until they were fetched once, and while the book is
  /// complete, waiting on the computer or paused (see [_letGoOfChunks]), or
  /// coming in a new voice ([readManifest] has the saved one's).
  BookManifest? get manifest => _staged ? null : _manifest;

  /// The book as the player opens it, once its chunks were fetched (kept
  /// while the chunk list itself is let go of).
  DocSummary? get doc => _kept?.doc ?? _manifest?.toDoc() ?? _lastDoc;
  DocSummary? _lastDoc;
  String? _skips; // of the chunk list let go of
  int? _listText; // and its [BookManifest.textVersion]

  /// Whether [doc] has another text on the computer than the one saved
  /// (false when either isn't known).
  bool _otherText(DocSummary doc) =>
      _textDone && _differs(textVersion, doc.textVersion);

  static bool _differs(int? a, int? b) => a != null && b != null && a != b;

  /// The book's chunk list: the one in memory while it is being fetched,
  /// else read from disk.
  Future<BookManifest?> readManifest() async =>
      manifest ?? await store.manifest(docId);

  /// Lets go of the chunk list while the loop doesn't need it: for good once
  /// the book is complete ([complete], which also drops the saved-part ids),
  /// and between looks while it waits on the computer or is paused (read
  /// back from disk by [_chunkList]). Held by every saved book it cost
  /// ~140 MB with 66 books (357k parts). Call right after a forced
  /// [_persist], which has taken the list already.
  void _letGoOfChunks({bool complete = false}) {
    final m = _manifest;
    if (m != null) {
      _lastDoc = m.toDoc();
      _skips = m.skips;
      _listText = m.textVersion;
      _manifest = null;
    }
    if (complete) _saved = null;
  }

  /// The chunk list again after [_letGoOfChunks] (once its last write is
  /// done), so a look carries on from what is saved.
  Future<BookManifest?> _chunkList() async {
    if (_manifest == null && _lastDoc != null) {
      await _persisting;
      _manifest ??= await store.manifest(_folder);
    }
    return _manifest;
  }

  bool get isActive =>
      status == BookDownloadStatus.starting ||
      status == BookDownloadStatus.transferring ||
      status == BookDownloadStatus.queued ||
      status == BookDownloadStatus.settingUp ||
      status == BookDownloadStatus.waiting ||
      status == BookDownloadStatus.storageFull;

  /// How long a download that lost the computer keeps the app listening
  /// for it in the background (see [holdsConnection]).
  static const offlineGrace = Duration(minutes: 10);
  DateTime? _offlineSince;

  /// Whether this download needs the app to keep listening for the computer
  /// (the foreground service): while active, and for [offlineGrace] after
  /// the connection dropped. Without that, a download cut off in the
  /// background (the computer restarted, a Wi-Fi blip) released the last
  /// hold, the phone stopped listening, and it stayed "offline" until the
  /// app was opened again.
  bool get holdsConnection {
    if (isActive) return true;
    final since = _offlineSince;
    return status == BookDownloadStatus.offline &&
        since != null &&
        _now().difference(since) < offlineGrace;
  }

  bool get isComplete => status == BookDownloadStatus.complete;

  /// What to show right now (transfer speed only while parts are arriving).
  ChunkProgress get shown {
    final live =
        status == BookDownloadStatus.transferring &&
        _now().difference(_lastBytesAt) < const Duration(seconds: 8);
    final p = progress;
    return ChunkProgress(
      saved: p.saved,
      total: p.total,
      bytes: p.bytes,
      preparing: p.preparing,
      readyToFetch: p.readyToFetch,
      avgChunkBytes: p.avgChunkBytes,
      computerKnown: p.computerKnown,
      bytesPerSecond: live ? _speed.rate(_now()) : null,
    );
  }

  /// Runs the download loop (no-op when already running or complete).
  void start() {
    if (_running || _stopped) return;
    _paused = false;
    _running = true;
    unawaited(_loop());
  }

  /// Comes up paused after an app restart: what an earlier run saved is read
  /// from disk (so the progress shows), but the desktop is not contacted and
  /// no loop runs until [resume]. A book found complete shows as complete.
  Future<void> restorePaused() async {
    _paused = true;
    _setStatus(BookDownloadStatus.paused);
    await _restore();
  }

  void pause() {
    // A complete book has nothing to pause (and has let go of its chunk
    // list: running its loop again would start it over).
    if (isComplete) return;
    _paused = true;
    slots?.release(this);
    _setStatus(BookDownloadStatus.paused);
    unawaited(_persist(force: true));
    _wakeUp();
  }

  void resume() {
    if (_stopped) return;
    _request();
    _paused = false;
    goneFromComputer = false;
    _quietLooks = 0;
    if (_running) {
      if (status == BookDownloadStatus.paused) {
        _setStatus(BookDownloadStatus.starting);
      }
      _wakeUp();
    } else {
      start();
    }
  }

  /// The computer's voice for this book, from the library list. A complete
  /// book saved in another voice is downloaded again in this one (the
  /// desktop re-queues a downloaded book when its voice changes). The old
  /// voice stays on the phone and plays until the new one is complete, as
  /// for a book whose voice changed mid-download ([_newManifest]).
  /// A complete book's loop has ended and an app start
  /// restores it from its size cache without asking the computer, so
  /// nothing else would notice. True when it started again.
  Future<bool> voiceOnComputer(String? engineId, String? voiceId) async {
    final d = _lastDoc;
    if (_stopped || _running || !isComplete || d == null) return false;
    if (engineId == null || voiceId == null) return false;
    if (d.engineId == engineId && d.voiceId == voiceId) return false;
    _forText = false;
    return _startAgain(d);
  }

  /// The computer read the book's text again, or leaves other parts out of
  /// it now (footnotes, references): a complete book gets what changed. As
  /// with a new voice, what is saved plays until that is complete.
  Future<bool> textOnComputer(DocSummary doc) async {
    final d = _lastDoc;
    if (_stopped || _running || !isComplete || d == null || !doc.isReady) {
      return false;
    }
    if (!_otherText(doc) &&
        !_differs(_listText, doc.textVersion) &&
        (_skips == null || _skips == doc.skips)) {
      return false;
    }
    _forText = true;
    return _startAgain(d);
  }

  /// The computer has now made all of the book, also the parts it could not
  /// make when this download ended without them.
  Future<bool> missingOnComputer(DocSummary doc) async {
    final d = _lastDoc, made = doc.preparedAt;
    if (_stopped || _running || !isComplete || d == null) return false;
    if (failedParts == 0 || made == null || made == _askedForMade) return false;
    _askedForMade = made; // once, whatever comes of it
    _forText = true;
    return _startAgain(d);
  }

  String? _askedForMade;

  /// A complete book's loop runs again.
  Future<bool> _startAgain(DocSummary d) async {
    // A complete book let go of its saved-part ids.
    final folder = _folder;
    final saved = await store.savedIds(folder);
    final bytes = await store.sizeBytes(folder);
    if (_stopped || _running || !isComplete || folder != _folder) return false;
    _saved = saved;
    _bytes = bytes;
    if (!_staged) _kept = _KeptAudio(d, bytes);
    _failedIds.clear();
    _kicked = false;
    _quietLooks = 0;
    _request();
    _setStatus(BookDownloadStatus.starting);
    start();
    return true;
  }

  /// The connection changed: look again now.
  void connectionChanged() {
    _kicked = false;
    _quietLooks = 0;
    _bundles = null; // maybe a different (newer) desktop now
    _lastPrioKey = '';
    _wakeUp();
  }

  /// The phone asks for the download (again): a new request.
  void _request() {
    requestedAt = _now();
    reached = false;
    onRequest?.call();
  }

  /// The request was dropped: never reached the computer in [staleAfter].
  bool get _expired => !reached && _now().difference(requestedAt) > staleAfter;

  void _wakeUp() {
    final w = _wake;
    if (w != null && !w.isCompleted) w.complete();
  }

  Future<void> _sleep(Duration d) async {
    final w = _wake = Completer<void>();
    final t = Timer(d, () {
      if (!w.isCompleted) w.complete();
    });
    await w.future;
    t.cancel();
  }

  void _setStatus(BookDownloadStatus s) {
    if (_stopped) return;
    // Paused in the middle of a look: what that still finds out doesn't show.
    if (_paused &&
        s != BookDownloadStatus.paused &&
        s != BookDownloadStatus.complete) {
      return;
    }
    if (s == status) {
      // Tell the manager once the offline grace has run out, so it can let
      // go of the connection.
      if (s == BookDownloadStatus.offline &&
          _offlineSince != null &&
          !holdsConnection) {
        _offlineSince = null;
        notifyListeners();
      }
      return;
    }
    // Only an active download going offline starts the grace (one restored
    // as offline, or already past it, doesn't).
    _offlineSince = s == BookDownloadStatus.offline && isActive ? _now() : null;
    status = s;
    notifyListeners();
  }

  void _notify() {
    if (!_stopped) notifyListeners();
  }

  /// Stops the download for good and returns once nothing of it can touch
  /// the disk any more: every write goes through [_write], which refuses
  /// once stopped, so only the writes already under way (and pending
  /// book.json writes) are waited for. With [discard] (the book is about to
  /// be deleted) nothing more is written at all, so the deletion can't be
  /// undone by a late write.
  ///
  /// Requests still out to the computer are not waited for: the loop
  /// notices it was stopped when they return, and writes nothing. Waiting
  /// for them (a book setting up fetches its text and pictures one by one)
  /// made one "Delete download" take a minute on a busy computer.
  Future<void> stop({bool discard = false}) async {
    if (discard) _discard = true;
    final first = !_stopped;
    _stopped = true;
    slots?.release(this);
    _wakeUp();
    if (first && !discard) unawaited(_persist(force: true));
    while (_writes > 0) {
      await (_writesIdle ??= Completer<void>()).future;
    }
    if (_persistBusy > 0) await _persisting;
  }

  int _writes = 0;
  Completer<void>? _writesIdle;

  /// Runs a disk write of this book, unless the download was stopped (then
  /// null); [stop] waits for the ones under way.
  Future<T?> _write<T>(Future<T> Function() f) async {
    if (_stopped) return null;
    _writes++;
    try {
      return await f();
    } finally {
      if (--_writes == 0) {
        final w = _writesIdle;
        _writesIdle = null;
        if (w != null && !w.isCompleted) w.complete();
      }
    }
  }

  @override
  void dispose() {
    if (!_stopped) unawaited(stop());
    super.dispose();
  }

  Future<void> _loop() async {
    try {
      await _restore();
      while (!_stopped && status != BookDownloadStatus.complete) {
        if (_paused) {
          slots?.release(this);
          _setStatus(BookDownloadStatus.paused);
          unawaited(_persist(force: true));
          _letGoOfChunks(); // nothing of this book is in flight now
          await _sleep(const Duration(hours: 1));
          continue;
        }
        if (_expired) {
          _stale = true;
          break;
        }
        final a = api();
        if (a == null) {
          slots?.release(this);
          _setStatus(BookDownloadStatus.offline);
          await _sleep(retry);
          continue;
        }
        try {
          final again = await _cycle(a);
          _timeouts = 0;
          if (status == BookDownloadStatus.complete) break;
          error = null;
          if (!again && !_paused) await _sleep(_nextPoll());
        } catch (e) {
          slots?.release(this);
          if (_stopped) break;
          if (e is TransferCancelled || e is TransferStalled) continue;
          if (e is _BookGone) {
            // Paused by the user meanwhile: that stays so if it comes back.
            if (_paused) continue;
            goneFromComputer = _gone = true;
            break;
          }
          if (isOutOfSpace(e)) {
            // The phone is full, not the connection: wait for space.
            error = null;
            _setStatus(BookDownloadStatus.storageFull);
            await _sleep(storageRetry);
            continue;
          }
          if (kDebugMode) debugPrint('download $docId: cycle failed: $e');
          // A timed-out request is usually just a busy link (several books
          // sharing it); only one that keeps timing out means the desktop
          // is gone. Reporting the first one dropped the connection for
          // every book, which then all started over and timed out again.
          if (e is TimeoutException) {
            if (++_timeouts >= 3) {
              _timeouts = 0;
              onTransportError?.call(e);
            }
          } else if (e is! ApiException && e is! FileSystemException) {
            onTransportError?.call(e);
          }
          error = e is ApiException && e.status == 409
              ? 'This book has no voice selected yet. Pick one on your computer.'
              : null;
          _kicked = false;
          _setStatus(
            e is ApiException && e.status != 401
                ? BookDownloadStatus.waiting
                : BookDownloadStatus.offline,
          );
          // The computer answered, and will say the same in a moment.
          await _sleep(
            e is ApiException && e.status != 401 ? _nextPoll() : retry,
          );
        }
      }
    } finally {
      slots?.release(this);
      _running = false;
    }
    // Stopped the same way: what is saved stays, paused, and nothing keeps
    // asking (or the app awake) for a book that isn't there.
    if ((_stale || _gone) && !_stopped) onStale?.call();
    _gone = false;
  }

  bool _gone = false;

  /// The download stopped because the computer no longer has the book.
  bool goneFromComputer = false;

  Duration _nextPoll() {
    final saved = progress.saved;
    if (saved != _savedAtLastLook) {
      _savedAtLastLook = saved;
      _quietLooks = 0;
    } else if (_quietLooks < 16) {
      _quietLooks++;
    }
    final d = poll * (1 << _quietLooks);
    return d < pollMax ? d : pollMax;
  }

  /// Writes book.json and the byte-total cache when something changed and
  /// [persistEvery] has passed since the last write (or [force]).
  Future<void> _persist({bool force = false}) {
    final m = _manifest;
    if (m == null || !_dirty || _discard) return _persisting;
    final now = _now();
    if (!force && now.difference(_persistedAt) < persistEvery) {
      return _persisting;
    }
    _persistedAt = now;
    _dirty = false;
    final bytes = _bytes, parts = _savedOf(m);
    final folder = _folder;
    _persistBusy++;
    return _persisting = _persisting.then((_) async {
      try {
        // The parts first: size.json vouches for them.
        await store.flush();
        if (_discard) return;
        await store.writeManifest(m, folder: folder);
        await store.writeSizeCache(folder, bytes, parts);
      } catch (_) {
        _dirty = true;
      } finally {
        _persistBusy--;
      }
    });
  }

  /// How many of the parts [m] plays are saved. Saved ones it leaves out now
  /// don't count: they made a book with holes look whole ([_restoreFinished]).
  int _savedOf(BookManifest? m) {
    final saved = _saved ?? const <String>{};
    if (m == null) return saved.length;
    return m.playable.where((c) => saved.contains(c.id)).length;
  }

  /// Reads what an earlier run left on disk.
  /// (What can't be read is fetched again.)
  Future<void> _restore() =>
      _restoring ??= _readSaved().catchError((Object _) {});
  Future<void>? _restoring;

  Future<void> _readSaved() async {
    await store.recoverSwap(docId);
    BookManifest? main;
    if (store.hasReplacement(docId)) {
      // A new voice was still coming in: carry on with it; the saved one is
      // what plays meanwhile.
      final m = main = await store.manifest(docId);
      _staged = true;
      if (m != null) {
        final cache = await store.sizeCache(docId);
        _kept = _KeptAudio(
          m.toDoc(),
          cache?.bytes ?? await store.sizeBytes(docId),
        );
      }
    }
    final saved = _manifest = await store.manifest(_folder);
    _ownText = main != null && saved != null && !_sameText(main, saved);
    // The book's text was saved by an earlier run: don't fetch it (several
    // MB for a big book) again at every app start. Its pictures are looked
    // through once more (only the missing ones are fetched).
    _textDone =
        await File(store.bookTextPath(_textFolder)).exists() &&
        await File(store.textChunksPath(_textFolder)).exists();
    if (await _restoreFinished()) return;
    await _write(() => store.deleteStaleTemps(_folder));
    // The pictures are always in the book's own folder.
    if (_staged) await _write(() => store.deleteStaleTemps(docId));
    await _write(() => store.dropDamaged(_folder));
    _saved = await store.savedIds(_folder);
    final m = _manifest;
    var bytes = await store.cachedSize(_folder, _savedOf(m));
    if (bytes == null) {
      bytes = await store.sizeBytes(_folder);
      if (m != null) {
        final b = bytes;
        try {
          await _write(() => store.writeSizeCache(_folder, b, _savedOf(m)));
        } catch (_) {}
      }
    }
    _bytes = bytes;
    if (m != null) {
      _recount(m, const {});
      final done = progress.total > 0 && progress.saved >= progress.total;
      if (done) {
        _setComplete();
      } else if (_paused) {
        _letGoOfChunks();
      }
    }
    _notify();
  }

  /// A finished book comes back from its size cache alone: listing the
  /// thousands of part files of every finished book at each start is what
  /// made opening the app slow. True when that was enough.
  Future<bool> _restoreFinished() async {
    final m = _manifest;
    if (m == null) return false;
    final total = m.playable.length;
    final cache = await store.sizeCache(_folder);
    if (cache == null || total == 0 || cache.parts < total) return false;
    // Only book.json / size.json are rewritten once a book is complete.
    await store.deleteTemps(_folder, const ['book.json', 'size.json']);
    _bytes = cache.bytes;
    progress = ChunkProgress(
      saved: total,
      total: total,
      bytes: cache.bytes,
      preparing: 0,
      avgChunkBytes: (cache.bytes / total).round(),
    );
    _setComplete();
    _notify();
    return true;
  }

  /// The book is complete. A new voice takes the place of the old one now,
  /// or, while the player has the book open, once it is closed.
  void _setComplete() {
    if (_staged) _promote();
    _setStatus(BookDownloadStatus.complete);
    _letGoOfChunks(complete: true);
  }

  void _promote() {
    try {
      if (store.promote(docId)) {
        _staged = false;
        _ownText = false;
        _kept = null;
        onNewVoice?.call();
        return;
      }
    } catch (_) {
      return; // both voices are still there; tried again at the next start
    }
    unawaited(
      store.whenFree(docId).then((_) {
        // Meanwhile the voice may have changed again (then a later
        // [_setComplete] does this).
        if (_stopped || _running || !_staged || !isComplete) return;
        _promote();
        _notify();
      }),
    );
  }

  /// First chunk to fetch: the one holding the desktop's reading position.
  int _startIndex(BookManifest m, DocSummary? doc) {
    final sid = doc != null ? doc.resumeSentenceId : m.startSentenceId;
    if (sid == null) return 0;
    final i = m.chunks.indexWhere((c) => c.sentenceIds.contains(sid));
    return i < 0 ? 0 : i;
  }

  /// The playable chunks in fetch order: from [start] to the end, then the
  /// part before it.
  static List<StreamChunk> fetchOrder(List<StreamChunk> chunks, int start) {
    final s = start.clamp(0, chunks.length);
    return [
      for (final c in [...chunks.skip(s), ...chunks.take(s)])
        if (!c.skipped) c,
    ];
  }

  /// The computer said which parts it has made (since the app started).
  bool _asked = false;

  void _recount(BookManifest m, Set<String> ready) {
    final play = m.playable;
    final saved = _saved ?? const <String>{};
    var have = 0, preparing = 0, fetchable = 0;
    for (final c in play) {
      if (saved.contains(c.id)) {
        have++;
      } else if (_failedIds.contains(c.id)) {
        // given up on
      } else if (ready.contains(c.id)) {
        fetchable++;
      } else {
        preparing++;
      }
    }
    progress = ChunkProgress(
      saved: have,
      total: play.length - _failedIds.length,
      bytes: _bytes,
      preparing: preparing,
      readyToFetch: fetchable,
      avgChunkBytes: have == 0 ? 0 : (_bytes / have).round(),
      computerKnown: _asked,
    );
    failedParts = _failedIds.length;
  }

  /// One look at the desktop plus one batch of fetching. True when there may
  /// be more to fetch right away.
  Future<bool> _cycle(DownloadApi a) async {
    // Setting a book up (its chunk list, text and pictures, MBs for a big
    // book) takes a turn like fetching parts does: 17 books starting at
    // once used to clog every connection before any part came through.
    await _chunkList();
    if (_stopped) return false;
    if (_manifest == null || _manifest!.chunks.isEmpty || !_textDone) {
      final go = await _takeTurn();
      if (go != true) return go == null;
      // Not "Queued" any more: it holds a turn.
      _setStatus(BookDownloadStatus.settingUp);
    }
    var m = _manifest;
    DocSummary? doc;
    try {
      doc = await a.getDoc(docId);
    } catch (e) {
      // Gone from the computer: no other request will do better.
      if (e is ApiException && e.notFound) throw _BookGone();
      if (m == null) rethrow;
    }
    if (_stopped) return false;
    // Being read again just now: its text and parts are about to change.
    if (doc != null && !doc.isReady) {
      slots?.release(this);
      _setStatus(BookDownloadStatus.waiting);
      return false;
    }
    final voiceChanged =
        m != null &&
        doc != null &&
        doc.engineId != null &&
        doc.voiceId != null &&
        (doc.engineId != m.engineId || doc.voiceId != m.voiceId);
    // The list and the text come in separate requests, either of which can
    // fail with the book changing before the next look.
    final textChanged =
        doc != null &&
        (_otherText(doc) || _differs(m?.textVersion, doc.textVersion));
    final skipsChanged =
        m != null && doc != null && m.skips != null && m.skips != doc.skips;
    // Changed back meanwhile.
    if (!voiceChanged && !textChanged && !_staged) _kept = null;
    if (m == null ||
        m.chunks.isEmpty ||
        voiceChanged ||
        textChanged ||
        skipsChanged ||
        _chunksChanged) {
      m = await _newManifest(a, doc, m, voiceChanged: voiceChanged);
      if (m == null) return false; // stopped meanwhile
    }
    final book = m;
    final order = fetchOrder(book.chunks, _startIndex(book, doc));
    final saved = _saved ??= {};

    // Ask for the whole book (and the part at the listener first).
    final since = _now().difference(_kickedAt);
    if (prepare && (!_kicked || since > const Duration(minutes: 5))) {
      final stillNeeded = [
        for (final c in order)
          if (!saved.contains(c.id) && !_failedIds.contains(c.id)) c.id,
      ];
      if (stillNeeded.isNotEmpty) {
        final added = await a.synthesizeAll(docId);
        if (_stopped) return false;
        if (added == true && !queuedByPhone) {
          queuedByPhone = true;
          onQueuedByPhone?.call();
        }
      }
      _kicked = true;
      _kickedAt = _now();
    }
    if (!reached) {
      reached = true;
      onRequest?.call();
    }
    // The text before any audio: with it the book can be read, by the phone
    // voice too, while the audio comes in part by part. The pictures come
    // alongside the audio. (Not while the computer can't say which text it
    // has: a later one wouldn't be noticed then.)
    if (!_textDone && doc != null) {
      await _saveText(a, doc);
      if (_stopped) return false;
    }
    _textWithChunks = null;
    if (_textDone && !_picturesDone && !_extrasRunning) {
      _extras = _savePictures(a);
    }

    // What the computer has finished.
    final dur = await a.getDurations(docId, book.engineId, book.voiceId);
    if (_stopped) return false;
    if (dur.length != book.chunks.length) {
      // The computer's chunk list changed (the book was extracted again):
      // the next cycle starts from the new list.
      _chunksChanged = true;
      return true;
    }
    final ready = <String>{};
    for (var i = 0; i < book.chunks.length; i++) {
      final d = i < dur.length ? dur[i] : null;
      if (d != null) {
        ready.add(book.chunks[i].id);
        // Refresh known durations too: the desktop's figure includes the
        // pause it appends to each chunk (and changes with the chunk list),
        // and the saved-parts total in the Downloads list is built from
        // these, so a stale one would disagree with the player's.
        final old = book.durations[book.chunks[i].id];
        if (old == null || (old - d).abs() > 0.005) {
          book.durations[book.chunks[i].id] = d;
          _dirty = true;
        }
      }
    }
    _asked = true;
    if (prepare) await _prioritizeAhead(a, order, ready, saved);
    final todo = [
      for (final c in order)
        if (ready.contains(c.id) &&
            !saved.contains(c.id) &&
            !_failedIds.contains(c.id))
          c,
    ];
    _recount(book, ready);

    if (todo.isEmpty) {
      // Nothing to fetch now: let another book go (once this one's text and
      // pictures are in, so books setting up don't pile onto the link).
      if (_extrasRunning) await _extras;
      slots?.release(this);
      if (_stopped || _paused) return false;
      // Nothing looks at a finished book again, so it isn't finished while
      // its text or a picture is still to come (a request that failed). A
      // few tries only: the computer may never have it.
      if (!_textDone || !_picturesDone) {
        if (doc == null || ++_extrasTries < 4) return false;
      } else {
        _extrasTries = 0;
      }
      if (progress.preparing == 0) return await _finish();
      if (!prepare) {
        // Sent as it is: what the computer had is here.
        _setStatus(BookDownloadStatus.waiting);
        unawaited(_persist(force: true));
        _letGoOfChunks();
        _notify();
        onSentAll?.call();
        return false;
      }
      // Only parts the computer failed on are left?
      try {
        final s = await a.synthesisProgress(docId, book.engineId, book.voiceId);
        if (s.total > 0 && s.fraction < 1 && s.failed > 0) {
          if (s.pending + s.synthesizing == 0) {
            for (final c in order) {
              if (!ready.contains(c.id) && !saved.contains(c.id)) {
                _failedIds.add(c.id);
              }
            }
            _recount(book, ready);
            if (progress.saved >= progress.total) return await _finish();
          }
        }
      } on FileSystemException {
        rethrow; // from _finish: the phone is full
      } catch (_) {}
      _setStatus(BookDownloadStatus.waiting);
      unawaited(_persist(force: true));
      _letGoOfChunks();
      _notify();
      return false;
    }

    // Wait for a turn when other books are already downloading.
    final go = await _takeTurn();
    if (go != true) return go == null;

    // Stays "storage full" until a part is really saved again.
    if (status != BookDownloadStatus.storageFull) {
      _setStatus(BookDownloadStatus.transferring);
    }
    final before = progress.saved + _failedIds.length;
    // False when none of it came: listed as ready, but not there when asked
    // for (just cleaned up on the computer). Looked at again in a while, not
    // over and over.
    bool gotSome() {
      if (progress.saved + _failedIds.length > before) return true;
      slots?.release(this);
      return false;
    }

    var part = todo.take(batch).toList();
    if (_bundles != false) {
      // Everything already known to be ready goes in back-to-back
      // requests; the computer's list is only looked at again once they
      // are in, or after [relook] (the listener may have moved, more parts
      // may be ready). Looking again before every request (its durations
      // list is a whole-book request of its own) cost as much as the
      // transfer itself.
      final lookedAt = _now();
      var at = 0;
      while (true) {
        if (!await _fetchBundled(a, book, part, ready)) {
          if (at == 0) {
            _bundles = false; // an older desktop: part by part from now on
            break;
          }
          return gotSome(); // look again
        }
        _bundles = true;
        at += part.length;
        await _persist(force: _paused || _stopped);
        _recount(book, ready);
        _notify();
        if (_stopped || _paused || at >= todo.length) return gotSome();
        if (_now().difference(lookedAt) >= relook) return gotSome();
        part = todo.skip(at).take(batch).toList();
      }
    }
    var next = 0;
    final failedHere = <Object>[];
    Future<void> worker() async {
      while (!_stopped && !_paused && failedHere.isEmpty) {
        if (next >= part.length) return;
        final c = part[next++];
        try {
          await _fetchOne(a, book, c);
        } on ApiException catch (e) {
          if (e.gone) {
            _failedIds.add(c.id);
            _recount(book, ready);
            continue;
          }
          failedHere.add(e);
        } catch (e) {
          failedHere.add(e);
        }
      }
    }

    await Future.wait([for (var i = 0; i < concurrency; i++) worker()]);
    await _persist(force: _paused || _stopped);
    if (failedHere.isNotEmpty) throw failedHere.first;
    _recount(book, ready);
    _notify();
    return gotSome();
  }

  /// Waits for one of the [slots] (showing "Queued" meanwhile). True when
  /// this book holds one; false when it was stopped or paused meanwhile;
  /// null when it left the line otherwise (look again).
  Future<bool?> _takeTurn() async {
    if (_stopped || _paused) return false;
    final s = slots;
    if (s == null || s.holds(this)) return true;
    _setStatus(BookDownloadStatus.queued);
    await s.acquire(this);
    if (_stopped || _paused) {
      s.release(this); // not kept from the books in line
      return false;
    }
    return s.holds(this) ? true : null;
  }

  /// Set when the computer's chunk list no longer lines up with the saved
  /// one; the next cycle fetches it again.
  bool _chunksChanged = false;

  /// (Re)builds the book's chunk list from the computer. When the voice
  /// changed, the parts saved so far stay as they are and the new voice gets
  /// its own folder, which takes their place once complete; a new voice that
  /// was itself still coming in is dropped, as it never got to play. When
  /// only the chunk list changed, parts whose id is gone are dropped. Null
  /// when the download was stopped meanwhile.
  Future<BookManifest?> _newManifest(
    DownloadApi a,
    DocSummary? doc,
    BookManifest? old, {
    required bool voiceChanged,
  }) async {
    final e = doc?.engineId, v = doc?.voiceId;
    if (doc == null) {
      throw ApiException(502, 'The computer could not describe the book');
    }
    if (e == null || v == null) {
      throw ApiException(409, 'This book has no voice selected yet.');
    }
    final chunks = await a.getChunks(
      docId,
      onText: (text) => _textWithChunks = (doc, text),
    );
    if (_stopped) return null;
    BookManifest listFor() => BookManifest(
      docId: docId,
      title: doc.title,
      engineId: e,
      voiceId: v,
      chunks: chunks,
      startSentenceId: doc.startSentenceId,
      startChapterId: doc.startChapterId,
      skips: doc.skips,
      textVersion: doc.textVersion,
    );
    // The same voice, but the computer read the text again: a whole book
    // keeps the audio it has until the new one is complete too. Not when it
    // only got longer: all it has stays right.
    bool wholeOther(BookManifest? m) {
      final have = _saved ?? const <String>{};
      return m != null &&
          m.playable.isNotEmpty &&
          m.playable.every((c) => have.contains(c.id)) &&
          !_sameText(m, listFor(), orLonger: true);
    }

    final wasStaged = _staged;
    var beside = voiceChanged || (!wasStaged && wholeOther(old));
    if (beside && old != null) {
      await _persist(force: true); // what was saved so far, as it is now
      if (wasStaged) {
        await _write(() => store.deleteReplacement(docId));
        if (_stopped) return null;
        final main = await store.manifest(docId);
        final ids = await store.savedIds(docId);
        final bytes = await store.sizeBytes(docId);
        _staged = false;
        _ownText = false;
        _textDone = await File(store.bookTextPath(docId)).exists();
        _picturesDone = false;
        _manifest = old = main;
        _saved = ids;
        _bytes = bytes;
        // Back to the voice that is on the phone: carry on with that one.
        voiceChanged = main == null || main.engineId != e || main.voiceId != v;
        // (Not in place when its text changed too: it is whole.)
        beside = voiceChanged || wholeOther(main);
        if (!beside) _kept = null;
      }
      if (beside && old != null && (_saved?.isNotEmpty ?? false)) {
        _kept = _KeptAudio(old.toDoc(), _bytes);
        _staged = true;
        _saved = {};
        _bytes = 0;
        _recount(old, const {});
      }
      if (_stopped) return null;
    }
    final m = listFor();
    if (old != null && old.chunks.isNotEmpty) {
      final same = _sameText(old, m);
      // The text saved with the old chunk list no longer goes with it.
      if (!same || _otherText(doc)) {
        _textDone = _picturesDone = false;
        _texts++;
      }
      // A folder of its own, still empty.
      final fresh = _staged && beside;
      if (voiceChanged || fresh) {
        _ownText = _staged && !same;
      } else if (_staged && !same && !_ownText) {
        // Another text while the new voice was coming in: the saved one that
        // still plays keeps its own.
        final main = await store.manifest(docId);
        _ownText = main != null && !_sameText(main, m);
      }
      final before = {for (final c in old.chunks) c.id: c};
      final stay = {
        for (final c in chunks)
          if (before[c.id]?.sameAudio(c) ?? false) c.id,
      };
      final drop = {
        if (!voiceChanged && !fresh)
          for (final id in _saved ?? const <String>{})
            if (!stay.contains(id)) id,
      };
      if (!voiceChanged && !fresh) {
        // Durations of the parts that stay are still right.
        for (final c in chunks) {
          final d = stay.contains(c.id) ? old.durations[c.id] : null;
          if (d != null) m.durations[c.id] = d;
        }
      }
      if (drop.isNotEmpty) {
        await store.deleteParts(_folder, drop);
        _saved?.removeAll(drop);
        _bytes = await store.sizeBytes(_folder);
      }
      _failedIds.clear();
      _kicked = false;
      _lastPrioKey = '';
      _dirty = true;
      if (_stopped) return null;
    }
    final loose = _saved;
    if (old == null && loose != null && loose.isNotEmpty) {
      // Without their chunk list (the phone was full when it was written)
      // nobody knows which voice or text these are.
      await store.deleteParts(_folder, loose.toList());
      if (_stopped) return null;
      loose.clear();
      _bytes = 0;
    }
    if (old != null) {
      // It counted the parts of the list before.
      await _write(() => store.deleteSizeCache(_folder));
    }
    // On the disk before it counts: when the phone is full this throws, and
    // the next look does it all again. Parts saved without it would be taken
    // for those of the list before, in its voice.
    // And after the last write of the list before, which would undo it.
    await _persisting;
    _dirty = false;
    await _write(
      () => store.writeManifest(m, folder: _staged ? _folder : null),
    );
    if (_stopped) return null;
    store.noteChanged(_folder);
    _chunksChanged = false;
    _replacementFailed = false;
    _manifest = m;
    _dirty = true;
    _recount(m, const {});
    return m;
  }

  /// The next parts the computer has not made yet, in order, are asked for
  /// explicitly. Sent as `background`: current desktops ignore it (the book
  /// is already queued by `synthesis/all` and the queue order must hold);
  /// older ones in "balanced" GPU mode only synthesized parts near a
  /// listener, and served this after a listener's own requests.
  Future<void> _prioritizeAhead(
    DownloadApi a,
    List<StreamChunk> order,
    Set<String> ready,
    Set<String> saved,
  ) async {
    final next = <String>[];
    for (final c in order) {
      if (ready.contains(c.id) ||
          saved.contains(c.id) ||
          _failedIds.contains(c.id)) {
        continue;
      }
      next.add(c.id);
      if (next.length >= priorityWindow) break;
    }
    if (next.isEmpty) return;
    final key = '${next.first}:${next.length}';
    final now = _now();
    if (key == _lastPrioKey &&
        now.difference(_lastPrioAt) < const Duration(seconds: 20)) {
      return;
    }
    try {
      await a.prioritize(docId, next, background: true);
      _lastPrioKey = key;
      _lastPrioAt = now;
    } on ApiException {
      // Not worth stopping the download for.
    }
  }

  String _lastPrioKey = '';
  DateTime _lastPrioAt = DateTime.fromMillisecondsSinceEpoch(0);

  Future<bool> _finish() async {
    if (progress.saved < progress.total && progress.preparing > 0) return false;
    if (!_staged) {
      unawaited(_persist(force: true)); // takes the book and count first
      _setComplete();
      return true;
    }
    if (_failedIds.isNotEmpty ||
        progress.total == 0 ||
        progress.saved < progress.total) {
      // A voice with holes never replaces audio that plays: the old one
      // stays, and the missing parts are asked for again at the next looks.
      _failedIds.clear();
      _replacementFailed = true;
      _setStatus(BookDownloadStatus.waiting);
      await _persist(force: true);
      _letGoOfChunks();
      _notify();
      return false;
    }
    // Everything of the new voice has to be on disk before the old one goes.
    final m = _manifest!;
    await _persisting;
    await _write(() async {
      await store.flush();
      await store.writeManifest(m, folder: _folder);
      await store.writeSizeCache(_folder, _bytes, _savedOf(m));
    });
    if (_stopped) return false;
    _dirty = false;
    _setComplete();
    return true;
  }

  /// Whether the desktop serves many parts per request (null: not known
  /// yet on this connection).
  bool? _bundles;

  /// Fetches [part] in one request and saves each part the moment its
  /// bytes are in, while the rest are still arriving (a part's save waits
  /// on a disk sync, so one after the other they halved the speed; run
  /// together the syncs overlap). False when the desktop has no
  /// bundle route.
  Future<bool> _fetchBundled(
    DownloadApi a,
    BookManifest m,
    List<StreamChunk> part,
    Set<String> ready,
  ) async {
    final byId = {for (final c in part) c.id: c};
    final saves = <Future<void>>[];
    Object? failed;
    bool cancelled() => _stopped || _paused || failed != null;
    final ok = await a.chunkBundle(
      docId,
      [for (final c in part) c.id],
      m.engineId,
      m.voiceId,
      (p) {
        final c = byId[p.id];
        if (c == null || cancelled()) return;
        if (p.failed) {
          _failedIds.add(c.id);
          _recount(m, ready);
          return;
        }
        if (!p.ready) return; // not made after all; seen again next cycle
        final text = StreamChunk.shortHash(p.meta?['text_hash']);
        if (text != null && c.textHash != null && text != c.textHash) {
          // The book changed after the list was fetched: an id is only a
          // place in it, so this is audio of a newer text.
          _chunksChanged = true;
          return;
        }
        List<ChunkWord>? words;
        try {
          final meta = p.meta;
          if (meta != null) words = ChunkWord.listFromJson(meta);
        } catch (_) {
          words = null; // read-along falls back to sentence-level highlighting
        }
        saves.add(
          _save(m, c, p.audio!, words).catchError((Object e) {
            failed ??= e;
          }),
        );
      },
      cancelled: cancelled,
    );
    await Future.wait(saves);
    final f = failed;
    if (f != null) throw f;
    return ok;
  }

  Future<void> _fetchOne(DownloadApi a, BookManifest m, StreamChunk c) async {
    final audio = await a.chunkAudio(docId, c.id, m.engineId, m.voiceId);
    if (audio == null) return; // not there after all; seen again next cycle
    if (_stopped) return;
    List<ChunkWord>? words;
    try {
      words = await a.chunkWords(docId, c.id, m.engineId, m.voiceId);
    } catch (e) {
      if (e is ApiException && !e.gone && e.status >= 500) rethrow;
      words = null; // read-along falls back to sentence-level highlighting
    }
    await _save(m, c, audio, words);
  }

  Future<void> _save(
    BookManifest m,
    StreamChunk c,
    Uint8List audio,
    List<ChunkWord>? words,
  ) async {
    if (_stopped || !identical(m, _manifest)) return;
    final n = await _write(
      () => store.saveChunk(
        _folder,
        c.id,
        opus: audio,
        durationS: m.durations[c.id],
        words: words,
      ),
    );
    if (n == null) return; // stopped meanwhile
    _saved!.add(c.id);
    _dirty = true;
    if (status == BookDownloadStatus.storageFull) {
      _setStatus(BookDownloadStatus.transferring);
    }
    _bytes += n;
    _lastBytesAt = _now();
    _speed.add(n, _lastBytesAt);
    // Incremental: re-counting all chunks per saved part is O(book).
    final p = progress;
    final have = p.saved + 1;
    progress = ChunkProgress(
      saved: have,
      total: p.total,
      bytes: _bytes,
      preparing: p.preparing,
      readyToFetch: p.readyToFetch > 0 ? p.readyToFetch - 1 : 0,
      avgChunkBytes: (_bytes / have).round(),
      computerKnown: p.computerKnown,
    );
    _notify();
  }

  /// The book's text (read-along, chapters), saved once. A failure other
  /// than a full phone is left for the next look: the audio needn't wait.
  Future<void> _saveText(DownloadApi a, DocSummary doc) async {
    final folder = _textFolder;
    final came = _textWithChunks;
    _textWithChunks = null;
    try {
      final have = await savedText?.call(doc);
      if (have != null) {
        try {
          final chunks = await File(have.chunks).readAsString();
          final book = await File(have.book).readAsString();
          await _write(() async {
            await ChunkStore.writeText(store.textChunksPath(folder), chunks);
            await ChunkStore.writeText(store.bookTextPath(folder), book);
          });
          if (_stopped) return;
          _textDone = true;
          noteTextVersion(doc.textVersion);
          return;
        } on FileSystemException catch (e) {
          if (isOutOfSpace(e)) rethrow;
          // Gone meanwhile: fetched below.
        }
      }
      final text = came != null && identical(came.$1, doc)
          ? came.$2
          : await a.getTextChunks(docId);
      await _write(() => writeTextSidecar(store.textChunksPath(folder), text));
      final b = await a.getBookText(docId);
      if (_stopped) return;
      if (!b.isEmpty) {
        await _write(
          () => ChunkStore.writeText(
            store.bookTextPath(folder),
            jsonEncode(b.withVersion(doc.textVersion).toJson()),
          ),
        );
      }
      if (_stopped) return;
      _textDone = true;
      noteTextVersion(doc.textVersion);
    } catch (e) {
      if (isOutOfSpace(e)) rethrow;
    }
  }

  /// The translation of a book being learned, beside its text. Optional:
  /// without it the book is still complete.
  Future<void> _saveTranslation(DownloadApi a, String folder, int text) async {
    try {
      final r = await a.getReferenceText(docId);
      if (_stopped || text != _texts) return;
      await _write(() => writeReference(store.textChunksPath(folder), r));
    } catch (e) {
      if (isOutOfSpace(e)) rethrow;
    }
  }

  /// The pictures of the saved text and the cover (the missing ones), and
  /// the translation.
  Future<void> _savePictures(DownloadApi a) async {
    _extrasRunning = true;
    final text = _texts; // another one meanwhile: they are for the one before
    final folder = _textFolder;
    try {
      final cover = await a.cover(docId);
      final save = saveCover;
      if (cover != null && save != null) await _write(() => save(cover));
      final path = store.bookTextPath(folder);
      if (await File(path).exists()) {
        final b = await readJsonFile(path, _imagesFromJson);
        await saveBookImages(
          a,
          store,
          docId,
          b,
          stopped: () => _stopped,
          write: _write,
        );
      }
      // Last, and beside the audio: most books have none, and nothing may
      // wait for it.
      if (text != _texts) return;
      await _saveTranslation(a, folder, text);
      if (text == _texts) _picturesDone = true;
    } catch (_) {
      // Tried again at the next look.
    } finally {
      _extrasRunning = false;
    }
  }

  /// A complete book that never got its text (or lost it) gets it now.
  Future<void> fetchMissingText(DocSummary doc) async {
    final a = api();
    if (a == null || !isComplete || _running || _textDone || _extrasRunning) {
      return;
    }
    try {
      await _saveText(a, doc);
      if (_textDone && !_stopped) await _savePictures(a);
    } catch (_) {} // the phone is full
  }
}

List<BookImage> _imagesFromJson(Object? j) =>
    BookText.fromJson(j as Map<String, dynamic>).images;

/// The computer doesn't have the book (any more).
class _BookGone implements Exception {}

/// The audio that stays on the phone while a new voice comes in.
class _KeptAudio {
  const _KeptAudio(this.doc, this.bytes);
  final DocSummary doc;
  final int bytes;
}

/// Saves the [images] of a book that are not on the phone yet (the
/// read-along view reads them from there offline). A missing one (404) is
/// skipped; any other failure is rethrown after the rest were tried, so the
/// caller can try again.
Future<void> saveBookImages(
  DownloadApi a,
  ChunkStore store,
  String docId,
  List<BookImage> images, {
  bool Function()? stopped,
  Future<void> Function(Future<void> Function() f)? write,
}) async {
  Object? failed;
  for (final i in images) {
    if (stopped?.call() ?? false) return;
    if (store.hasImage(docId, i.name)) continue;
    try {
      final bytes = await a.docImage(docId, i.name);
      if (stopped?.call() ?? false) return;
      if (bytes != null) {
        Future<void> save() => store.saveImage(docId, i.name, bytes);
        await (write == null ? save() : write(save));
      }
    } catch (e) {
      failed = e;
    }
  }
  if (failed != null) throw failed;
}
