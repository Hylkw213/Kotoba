import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/widgets.dart';
import 'package:sensors_plus/sensors_plus.dart';

import '../connect/connect_player.dart';
import '../protocol/book_text_loader.dart';
import '../protocol/models.dart';
import '../state/app_state.dart';
import '../state/bookmark_repository.dart';
import '../state/listening_repository.dart';
import '../storage/chunk_store.dart';
import '../storage/download.dart';
import '../protocol/stream_source.dart';
import 'audio_backend.dart';
import 'stream_backend.dart';
import 'now_playing_reporter.dart';
import 'player_controller.dart';
import 'logic/shake_detector.dart';
import 'player_store.dart';
import 'text_source.dart';

/// Reads a download's timeline sidecar; null when absent or unreadable.
Future<Timeline?> loadTimeline(String? path) async {
  if (path == null) return null;
  try {
    return Timeline.fromJson(
      jsonDecode(await File(path).readAsString()) as Map<String, dynamic>,
    );
  } catch (_) {
    return null; // unreadable sidecar: no chapters / sync
  }
}

/// The real accelerometer, ~50 Hz. Only subscribed while a sleep timer runs.
Stream<AccelSample> _accelerometer() => accelerometerEventStream(
  samplingPeriod: SensorInterval.gameInterval,
).map((e) => AccelSample(e.x, e.y, e.z));

/// Bridge to the OS media session (notification, lock screen, headset
/// buttons). Implemented on audio_service; tests pass null.
abstract class MediaSession {
  void attach(PlayerController? controller);
}

/// Owns the single active [PlayerController]; the mini player and the player
/// screen both read it. Also flushes pending position syncs when the
/// connection comes back and persists on app background.
class PlayerHost extends ChangeNotifier
    with WidgetsBindingObserver
    implements ConnectPlayer {
  PlayerHost({
    required this.app,
    required this.store,
    AudioBackend Function()? backendFactory,
    StreamingAudioBackend Function(DocSummary doc)? streamBackendFactory,
    this.session,
    this.chunkStore,
    this.findDownload,
    this.downloadsFor,
    this.bookmarks,
    this.listening,
    this.bookmarkPollEvery = const Duration(seconds: 60),
  }) : _backendFactory = backendFactory ?? JustAudioBackend.new,
       _streamFactory = streamBackendFactory,
       syncer = PositionSyncer(
         store: store,
         api: () => app.isConnected ? app.api : null,
         onTransportError: app.noteTransportError,
         onPushed: app.bumpLibrary,
       ),
       nowPlaying = NowPlayingReporter(
         api: () => app.isConnected ? app.api : null,
         deviceName: () => app.deviceName,
       ) {
    app.addListener(_onAppChanged);
    app.onPairingReset = () async {
      await store.clearAllPending();
      await bookmarks?.clear();
      await listening?.clear();
    };
  }

  final AppState app;
  final PlayerStore store;
  final MediaSession? session;

  /// The phone's chunk-by-chunk copies of books; when it has the book being
  /// streamed, saved chunks play from disk (see [LocalFirstChunkSource]).
  final ChunkStore? chunkStore;
  final PositionSyncer syncer;

  /// Bookmarks and notes (null in tests that do not need them).
  final BookmarkRepository? bookmarks;

  /// Listening sessions for the stats (null in tests that do not need them).
  final ListeningRepository? listening;

  /// How often bookmarks are pulled while connected and in the foreground
  /// (bookmarks made on the desktop show up without a reconnect).
  final Duration bookmarkPollEvery;
  Timer? _bookmarkPoll;
  bool _foreground = true;

  /// Tells the desktop what is playing (shared by every controller).
  final NowPlayingReporter nowPlaying;

  /// Looks a saved audiobook file up by export id (for [resumeLast]).
  final Download? Function(String exportId)? findDownload;

  /// All saved audiobook files of a document (for Connect's `open`).
  final List<Download> Function(String docId)? downloadsFor;

  /// Set by the Connect layer: called when any loaded book starts playing.
  void Function()? onStartedPlaying;
  final AudioBackend Function() _backendFactory;
  final StreamingAudioBackend Function(DocSummary doc)? _streamFactory;

  @override
  PlayerController? current;
  bool _wasConnected = false;

  /// Keeps the phone's listener (and so the desktop's dial-out link) open for
  /// as long as a book is loaded: the media session / foreground service keeps
  /// the process alive in the background, and streaming needs the link.
  void Function()? _releaseListen;

  void _syncListenHold() {
    if (current != null) {
      _releaseListen ??= app.holdListening();
    } else {
      _releaseListen?.call();
      _releaseListen = null;
    }
  }

  Future<void> _opening = Future<void>.value();

  /// Registers the lifecycle observer (not done in tests).
  void attachLifecycle() {
    WidgetsBinding.instance.addObserver(this);
    unawaited(syncer.flush());
    unawaited(bookmarks?.sync() ?? Future<void>.value());
    unawaited(listening?.sync() ?? Future<void>.value());
    _bookmarkPoll?.cancel();
    _bookmarkPoll = Timer.periodic(bookmarkPollEvery, (_) {
      if (_foreground && app.isConnected) unawaited(bookmarks?.sync());
    });
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) {
      _foreground = true;
      if (app.isConnected) unawaited(bookmarks?.sync());
    } else if (state == AppLifecycleState.paused ||
        state == AppLifecycleState.hidden) {
      _foreground = false;
    }
    if (state == AppLifecycleState.paused ||
        state == AppLifecycleState.detached) {
      current?.onBackground();
    }
  }

  void _onAppChanged() {
    final c = app.isConnected;
    if (c && !_wasConnected) {
      unawaited(syncer.flush());
      unawaited(bookmarks?.sync() ?? Future<void>.value());
      unawaited(listening?.sync() ?? Future<void>.value());
      nowPlaying.onConnected();
    }
    _wasConnected = c;
  }

  /// Opens the book that was played last, at its saved position, and starts
  /// it (headset play button / media resumption with the app not running).
  /// False when there is nothing to resume or it cannot be opened.
  @override
  Future<bool> resumeLast() async {
    try {
      final last = store.lastPlayed();
      if (last == null) return false;
      final PlayerController c;
      if (last.kind == 'download') {
        final d = findDownload?.call(last.id);
        if (d == null) return false;
        c = await open(d);
      } else {
        final doc =
            await chunkStore?.manifest(last.id).then((m) => m?.toDoc()) ??
            await _fetchDoc(last.id);
        if (doc == null) return false;
        c = await openStream(doc);
      }
      await c.play();
      return true;
    } catch (_) {
      return false;
    }
  }

  /// The last played book for the media resumption card, from local data
  /// only (null when unknown).
  Future<({String id, String docId, String title})?> lastBook() async {
    try {
      final last = store.lastPlayed();
      if (last == null) return null;
      if (last.kind == 'download') {
        final d = findDownload?.call(last.id);
        if (d == null) return null;
        return (id: last.id, docId: d.docId, title: d.docTitle);
      }
      final m = await chunkStore?.manifest(last.id);
      if (m == null) return null;
      return (id: last.id, docId: last.id, title: m.title);
    } catch (_) {
      return null;
    }
  }

  Future<DocSummary?> _fetchDoc(String docId) async {
    if (!app.isConnected) return null;
    try {
      return await app.api!.getDoc(docId);
    } catch (_) {
      return null;
    }
  }

  /// Loads [d] (or returns the already-loaded controller for it).
  Future<PlayerController> open(Download d) {
    final cur = current;
    if (cur != null && cur.download.exportId == d.exportId) {
      return Future.value(cur);
    }
    final r = _opening.then((_) => _open(d));
    _opening = r.then<void>((_) {}, onError: (Object _) {});
    return r;
  }

  Future<PlayerController> _open(Download d) async {
    final cur = current;
    if (cur != null && cur.download.exportId == d.exportId) return cur;
    session?.attach(null);
    await cur?.close();
    unawaited(store.saveLastPlayed('download', d.exportId));
    final tl = await loadTimeline(d.timelinePath);
    final c = PlayerController(
      download: d,
      backend: _backendFactory(),
      store: store,
      timeline: tl,
      syncer: syncer,
      nowPlaying: nowPlaying,
      onStartedPlaying: () => onStartedPlaying?.call(),
      autoRewindEnabled: () => app.autoRewind,
      skipBackSeconds: () => app.skipBackS,
      skipForwardSeconds: () => app.skipForwardS,
      shakeToExtendEnabled: () => app.shakeToExtend,
      accelerometer: _accelerometer,
      textSource: ApiTextSource(
        api: () => app.isConnected ? app.api : null,
        docId: d.docId,
        cachePath: textSidecarPath(d.path),
        book: BookTextLoader(
          api: () => app.isConnected ? app.api : null,
          docId: d.docId,
          cachePath: bookSidecarPath(d.path),
        ),
      ),
      fetchDoc: () async =>
          app.isConnected ? await app.api!.getDoc(d.docId) : null,
    );
    current = c;
    _syncListenHold();
    session?.attach(c);
    notifyListeners();
    await c.init();
    return c;
  }

  /// The id streaming playback of [docId] is stored under (position, speed).
  static String streamId(String docId) => 'stream-$docId';

  /// Streams [doc] from the desktop while it is still being synthesized (or
  /// returns the already-loaded controller for it). Needs a connection.
  Future<PlayerController> openStream(DocSummary doc) {
    final cur = current;
    if (cur != null && cur.download.exportId == streamId(doc.id)) {
      return Future.value(cur);
    }
    final r = _opening.then((_) => _openStream(doc));
    _opening = r.then<void>((_) {}, onError: (Object _) {});
    return r;
  }

  Future<PlayerController> _openStream(DocSummary doc) async {
    final cur = current;
    if (cur != null && cur.download.exportId == streamId(doc.id)) return cur;
    session?.attach(null);
    await cur?.close();
    unawaited(store.saveLastPlayed('stream', doc.id));
    // One fetch of the book's text.json serves both the chapters and the
    // read-along view's exact sentences.
    final saved = chunkStore != null && chunkStore!.hasBook(doc.id)
        ? chunkStore
        : null;
    final book = BookTextLoader(
      api: () => app.isConnected ? app.api : null,
      docId: doc.id,
      cachePath: saved?.bookTextPath(doc.id),
    );
    final remote = ApiChunkSource(
      api: () => app.isConnected ? app.api : null,
      doc: doc,
      onTransportError: app.noteTransportError,
      book: book,
    );
    final backend =
        _streamFactory?.call(doc) ??
        JustAudioStreamBackend(
          docId: doc.id,
          source: saved == null
              ? remote
              : LocalFirstChunkSource(
                  store: saved,
                  docId: doc.id,
                  remote: remote,
                  book: book,
                ),
        );
    final c = PlayerController(
      download: Download(
        exportId: streamId(doc.id),
        docId: doc.id,
        docTitle: doc.title,
        format: 'stream',
        filename: '',
        path: '',
        sizeBytes: 0,
        downloadedAt: DateTime.now(),
      ),
      backend: backend,
      store: store,
      syncer: syncer,
      nowPlaying: nowPlaying,
      onStartedPlaying: () => onStartedPlaying?.call(),
      autoRewindEnabled: () => app.autoRewind,
      skipBackSeconds: () => app.skipBackS,
      skipForwardSeconds: () => app.skipForwardS,
      shakeToExtendEnabled: () => app.shakeToExtend,
      accelerometer: _accelerometer,
      textSource: ApiTextSource(
        api: () => app.isConnected ? app.api : null,
        docId: doc.id,
        doc: doc,
        words: true,
        book: book,
        cachePath: saved?.textChunksPath(doc.id),
        localWords: saved == null
            ? null
            : (chunkId) => saved.readWords(doc.id, chunkId),
      ),
      knownDoc: doc,
      fetchDoc: () async =>
          app.isConnected ? await app.api!.getDoc(doc.id) : null,
    );
    current = c;
    _syncListenHold();
    session?.attach(c);
    notifyListeners();
    await c.init();
    return c;
  }

  @override
  Future<PlayerController?> openDoc(String docId) async {
    try {
      final cur = current;
      if (cur != null && cur.download.docId == docId) return cur;
      final saved = [...?downloadsFor?.call(docId)]
        ..sort((a, b) => b.downloadedAt.compareTo(a.downloadedAt));
      if (saved.isNotEmpty) return await open(saved.first);
      final doc =
          await _fetchDoc(docId) ??
          await chunkStore?.manifest(docId).then((m) => m?.toDoc());
      if (doc == null) return null;
      return await openStream(doc);
    } catch (_) {
      return null;
    }
  }

  /// Stops playback and removes the mini player / notification.
  @override
  Future<void> close() async {
    final c = current;
    current = null;
    _syncListenHold();
    session?.attach(null);
    notifyListeners();
    await c?.close();
  }

  @override
  void dispose() {
    app.removeListener(_onAppChanged);
    _bookmarkPoll?.cancel();
    _releaseListen?.call();
    _releaseListen = null;
    nowPlaying.dispose();
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }
}
