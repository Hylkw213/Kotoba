import 'dart:async';
import 'dart:io';

import 'package:flutter/widgets.dart';
import 'package:just_audio/just_audio.dart' show AudioPlayer;
import 'package:sensors_plus/sensors_plus.dart';

import '../connect/connect_player.dart';
import '../protocol/book_text_loader.dart';
import '../protocol/download_api.dart';
import '../protocol/kotoba_api.dart';
import '../protocol/models.dart';
import '../state/app_state.dart';
import '../state/bookmark_repository.dart';
import '../state/listening_repository.dart';
import '../state/local_books.dart';
import '../storage/chunk_store.dart';
import '../storage/download.dart';
import '../storage/json_file.dart';
import '../protocol/stream_source.dart';
import 'audio_backend.dart';
import 'stream_backend.dart';
import 'now_playing_reporter.dart';
import 'player_controller.dart';
import 'logic/shake_detector.dart';
import 'player_store.dart';
import 'phone_voice_source.dart';
import '../state/phone_voices.dart';
import '../state/text_library.dart';
import '../state/voice_choices.dart';
import '../state/reading_settings.dart';
import '../storage/words_cache.dart';
import 'learner_listening.dart';
import 'learning_model.dart';
import 'text_source.dart';

/// Reads a download's timeline sidecar; null when absent or unreadable.
Future<Timeline?> loadTimeline(String? path) async {
  if (path == null) return null;
  try {
    return await readJsonFile(path, _timelineFromJson);
  } catch (_) {
    return null; // unreadable sidecar: no chapters / sync
  }
}

Timeline _timelineFromJson(Object? j) =>
    Timeline.fromJson(j as Map<String, dynamic>);

/// The real accelerometer, ~50 Hz. Only subscribed at the end of a sleep
/// timer, with "Shake to extend" on.
/// None on the Linux dev build (the sensors plugin has no Linux side).
Stream<AccelSample> _accelerometer() => Platform.isLinux
    ? const Stream.empty()
    : accelerometerEventStream(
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
    this._streamPlayer,
    this.session,
    this.chunkStore,
    this.phoneVoices,
    this.texts,
    this.local,
    this.voiceChoices,
    this.beforeReopen,
    this.findDownload,
    this.downloadsFor,
    this.bookmarks,
    this.listening,
    this.reading,
    this.bookmarkPollEvery = const Duration(seconds: 60),
    this.listenGrace = const Duration(minutes: 10),
    bool Function(String docId)? onPhone,
  }) : _backendFactory = backendFactory ?? JustAudioBackend.new,
       _streamFactory = streamBackendFactory,
       syncer = PositionSyncer(
         store: store,
         api: () => app.isConnected ? app.api : null,
         onTransportError: app.noteSlowRequest,
         onPushed: app.bumpLibrary,
         hold: app.holdListening,
         onPhone: onPhone,
       ),
       nowPlaying = NowPlayingReporter(
         api: () => app.isConnected ? app.api : null,
         deviceName: () => app.deviceName,
       ) {
    app.addListener(_onAppChanged);
    app.onPairingReset = () async {
      await store.clearAllPending();
      await bookmarks?.clear();
      await listening?.clearComputer();
      await voiceChoices?.clear();
      await forgetSavedWords();
    };
  }

  final AppState app;
  final PlayerStore store;

  /// How the text looks and learners listen; null: the defaults.
  final ReadingPrefs? reading;

  /// Set after the first frame on a real phone ([attachSession]).
  MediaSession? session;

  /// Connects the OS media session once it is up (it starts after the
  /// first frame, so the app shows sooner).
  void attachSession(MediaSession s) {
    session = s;
    s.attach(current);
  }

  /// The phone's chunk-by-chunk copies of books; when it has the book being
  /// streamed, saved chunks play from disk (see [LocalFirstChunkSource]).
  final ChunkStore? chunkStore;

  /// Android's own voices; null: prepared audio only.
  final PhoneVoices? phoneVoices;

  /// The text of the books in the library, for the phone voice.
  final TextLibrary? texts;

  /// The books this phone read by itself.
  final LocalBooks? local;

  /// The computer's voices and what was asked of it (null in tests that do
  /// not need them).
  final VoiceChoices? voiceChoices;

  /// Called by [reopen] between closing a book and opening it again: the
  /// moment a new voice can take the place of the saved one.
  final void Function(String docId)? beforeReopen;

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

  /// What plays a streamed book's audio; tests put a fake here.
  final AudioPlayer Function()? _streamPlayer;

  @override
  PlayerController? current;

  /// A book opened from the Library (paused) while another one had been
  /// playing: it shows in the player screen, but [current] (its mini player,
  /// the headset button, "last played") stays the other book until this one
  /// is played. Closed when its screen closes without playing.
  PlayerController? preview;
  bool _wasConnected = false;

  /// The loaded book while it is being opened by the computer or a headset
  /// button: nobody shows its page then, so a page still open on the book it
  /// took over from does.
  PlayerController? get takenOver => _takingOver > 0 ? current : null;
  int _takingOver = 0;

  Future<T> _takeOver<T>(Future<T> Function() open) async {
    _takingOver++;
    try {
      return await open();
    } finally {
      _takingOver--;
    }
  }

  /// Keeps the phone's listener (and so the desktop's dial-out link) open
  /// while a book is loaded: the media session / foreground service keeps
  /// the process alive in the background, and streaming needs the link.
  /// A book left paused in the background lets it go after [listenGrace]
  /// (it costs battery); play, or coming back to the app, takes it again.
  /// (On screen the app listens anyway.)
  void Function()? _releaseListen;
  Timer? _graceTimer;
  PlayerController? _watched;
  final Duration listenGrace;

  void _syncListenHold() {
    final c = current;
    if (!identical(c, _watched)) {
      _watched?.removeListener(_onPlayState);
      _watched = c;
      _wasPlaying = false;
      c?.addListener(_onPlayState);
    }
    _onPlayState();
  }

  bool _wasPlaying = false;

  void _onPlayState() {
    final c = current;
    final paused = _wasPlaying && c != null && !c.playing;
    _wasPlaying = c?.playing ?? false;
    if (paused) notifyListeners(); // its place was saved
    if (c != null && (c.playing || c.loading)) {
      _graceTimer?.cancel();
      _graceTimer = null;
      _releaseListen ??= app.holdListening();
    } else if (c != null) {
      if (_foreground) {
        _graceTimer?.cancel();
        _graceTimer = null;
        _releaseListen ??= app.holdListening();
      } else if (_releaseListen != null) {
        // Paused in the background: keep it a while (a short pause
        // shouldn't drop the link), then let go.
        _graceTimer ??= Timer(listenGrace, _letGo);
      }
    } else {
      _letGo();
    }
  }

  void _letGo() {
    _graceTimer?.cancel();
    _graceTimer = null;
    _releaseListen?.call();
    _releaseListen = null;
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
      _tellOnScreen();
      if (app.isConnected) {
        unawaited(syncer.flush());
        unawaited(bookmarks?.sync());
        refreshLearning();
      }
      _onPlayState();
    } else if (state == AppLifecycleState.paused ||
        state == AppLifecycleState.hidden) {
      _foreground = false;
      _tellOnScreen();
      _onPlayState();
    }
    // From hidden on: that is when [AppState] lets the connection go.
    if (state == AppLifecycleState.hidden ||
        state == AppLifecycleState.paused ||
        state == AppLifecycleState.detached) {
      current?.onBackground();
      preview?.onBackground();
    }
  }

  void _tellOnScreen() {
    current?.onScreen = _foreground;
    preview?.onScreen = _foreground;
  }

  /// The computer's bookmarks changed, which it also says when a book came
  /// out of its Trash: what waited for that book goes too.
  void onBookmarksChanged() {
    unawaited(bookmarks?.sync());
    unawaited(syncer.flush());
    unawaited(listening?.sync());
  }

  void _onAppChanged() {
    final c = app.isConnected;
    if (c && !_wasConnected) {
      unawaited(syncer.flush(reconnected: true));
      unawaited(bookmarks?.sync() ?? Future<void>.value());
      unawaited(listening?.sync() ?? Future<void>.value());
      nowPlaying.onConnected();
      refreshLearning();
    }
    _wasConnected = c;
  }

  /// The text whose translation is read beside a book. The library's copy is
  /// kept up to date with the computer's (a translation made after the
  /// download comes there); [own] came with the audio.
  String? _translated(String docId, String? own) {
    final t = texts;
    return t != null &&
            t.has(docId) &&
            File(learningSidecarPath(t.chunksPath(docId))).existsSync()
        ? t.chunksPath(docId)
        : own;
  }

  /// Learning was turned on or off for a book that may be open.
  void refreshLearning() {
    for (final c in [current, preview]) {
      unawaited(c?.refreshLearning());
    }
  }

  /// The computer has another translation for [docId], or more of it.
  void referenceChanged(String docId) {
    unawaited(texts?.referenceChanged(docId));
    for (final c in [current, preview]) {
      if (c?.download.docId == docId) unawaited(c!.learning?.load());
    }
  }

  /// Opens the book that was played last, at its saved position, and starts
  /// it (headset play button / media resumption with the app not running).
  /// False when there is nothing to resume or it cannot be opened.
  @override
  Future<bool> resumeLast() => _takeOver(_resumeLast);

  Future<bool> _resumeLast() async {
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
            local?.doc(last.id) ??
            await chunkStore?.manifest(last.id).then((m) => m?.toDoc()) ??
            await _fetchDoc(last.id) ??
            texts?.doc(last.id);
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
      final title =
          m?.title ?? texts?.doc(last.id)?.title ?? local?.doc(last.id)?.title;
      if (title == null) return null;
      return (id: last.id, docId: last.id, title: title);
    } catch (_) {
      return null;
    }
  }

  Future<DocSummary?> _fetchDoc(String docId) async {
    if (!app.isConnected || LocalBooks.owns(docId)) return null;
    try {
      return await app.api!.getDoc(docId);
    } catch (_) {
      return null;
    }
  }

  /// The loaded (or previewed) controller for [exportId], if any.
  PlayerController? _loaded(String exportId) {
    for (final c in [current, preview]) {
      if (c != null && c.download.exportId == exportId) return c;
    }
    return null;
  }

  /// Loads [d] (or returns the already-loaded controller for it). With
  /// [preview] (a tap in the Library: opened paused) the book that was
  /// playing stays loaded until this one is played (see [preview]).
  Future<PlayerController> open(Download d, {bool preview = false}) {
    final have = _loaded(d.exportId);
    if (have != null) return _again(have);
    final r = _opening.then((_) => _open(d, preview));
    _opening = r.then<void>((_) {}, onError: (Object _) {});
    return r;
  }

  /// A book opened again while still loaded: the computer may have moved on
  /// since it was loaded, so the place question is checked again (#215).
  Future<PlayerController> _again(PlayerController c) {
    unawaited(c.recheckDesktop());
    return Future.value(c);
  }

  /// Makes room for a new controller: the previous preview goes; [current]
  /// goes too unless the new one is only a [preview] of a book while
  /// [current] has played. Returns whether the new one is a preview.
  Future<bool> _makeRoom(bool asPreview) async {
    final old = preview;
    preview = null;
    await old?.close();
    final cur = current;
    final keep = asPreview && cur != null && cur.hasPlayed;
    if (!keep) {
      session?.attach(null);
      current = null;
      await cur?.close();
    }
    return keep;
  }

  /// Puts [c] in place as the loaded book.
  void _install(PlayerController c, {required bool asPreview}) {
    c.onScreen = _foreground;
    if (asPreview) {
      preview = c;
    } else {
      current = c;
      _syncListenHold();
      session?.attach(c);
    }
    notifyListeners();
  }

  /// A previewed (or paused-opened) book is played for the first time: it
  /// becomes the loaded one and the book played before is closed.
  Future<void> _promote(PlayerController c, String kind, String id) async {
    if (preview == c) {
      preview = null;
      final old = current;
      current = c;
      _syncListenHold();
      session?.attach(c);
      notifyListeners();
      await old?.close();
    }
    if (current == c) unawaited(store.saveLastPlayed(kind, id));
  }

  /// The page of [c] was closed: saves its place, and the Library shows it.
  void pageClosed(PlayerController c) {
    c.onBackground();
    notifyListeners();
  }

  /// Closes [c] when it is the [preview] (its screen closed without playing
  /// it); the loaded book is left alone.
  Future<void> dropPreview(PlayerController c) async {
    if (preview != c) return;
    preview = null;
    notifyListeners();
    await c.close();
  }

  Future<PlayerController> _open(Download d, bool asPreview) async {
    final have = _loaded(d.exportId);
    if (have != null) return have;
    final isPreview = await _makeRoom(asPreview);
    if (!asPreview) unawaited(store.saveLastPlayed('download', d.exportId));
    final tl = await loadTimeline(d.timelinePath);
    late final PlayerController c;
    c = PlayerController(
      download: d,
      backend: _backendFactory(),
      store: store,
      timeline: tl,
      syncer: syncer,
      nowPlaying: nowPlaying,
      onStartedPlaying: () => onStartedPlaying?.call(),
      autoRewindEnabled: () => app.autoRewind,
      shakeToExtendEnabled: () => app.shakeToExtend,
      accelerometer: _accelerometer,
      textSource: ApiTextSource(
        api: () => app.isConnected ? app.api : null,
        docId: d.docId,
        cachePath: textSidecarPath(d.path),
        book: BookTextLoader(
          api: _textApi,
          docId: d.docId,
          cachePath: bookSidecarPath(d.path),
          savedChunks: () => readTextSidecar(textSidecarPath(d.path)),
        ),
      ),
      learning: LearningModel(
        docId: d.docId,
        api: () => app.isConnected ? app.api : null,
        language: () => app.learningLanguage(c.knownDoc ?? texts?.doc(d.docId)),
        textPath: _translated(d.docId, textSidecarPath(d.path)),
      ),
      fetchDoc: () async =>
          app.isConnected ? await app.api!.getDoc(d.docId) : null,
      beforeFirstPlay: asPreview
          ? () => _promote(c, 'download', d.exportId)
          : null,
    );
    _install(c, asPreview: isPreview);
    await c.init();
    return c;
  }

  DownloadApi? _textApi() {
    final a = app.api;
    return a == null || !app.isConnected ? null : KotobaDownloadApi(a);
  }

  /// The id streaming playback of [docId] is stored under (position, speed).
  static String streamId(String docId) => PlayerStore.bookId(docId);

  /// Streams [doc] from the desktop while it is still being synthesized (or
  /// returns the already-loaded controller for it). Needs a connection.
  ///
  /// With [waitForLoad] false it returns as soon as the player exists, while
  /// the book still loads (the player shows that), so a tap answers at once.
  Future<PlayerController> openStream(
    DocSummary doc, {
    bool preview = false,
    bool waitForLoad = true,
  }) {
    final have = _loaded(streamId(doc.id));
    if (have != null) return _again(have);
    final r = _opening.then((_) => _openStream(doc, preview, waitForLoad));
    _opening = r.then<void>((_) {}, onError: (Object _) {});
    return r;
  }

  /// Opens the streamed book of [c] again, for another prepared voice, at
  /// the same sentence. It goes on playing if it was.
  Future<PlayerController> reopen(PlayerController c) async {
    final doc = c.knownDoc!, playing = c.playing, wasPreview = preview == c;
    c.leaveVoice();
    if (wasPreview) {
      await dropPreview(c);
    } else {
      await close();
    }
    beforeReopen?.call(doc.id);
    final n = await openStream(doc, preview: wasPreview);
    n.continueFrom(c);
    if (playing && n.error == null) unawaited(n.play());
    return n;
  }

  Future<PlayerController> _openStream(
    DocSummary doc,
    bool asPreview, [
    bool waitForLoad = true,
  ]) async {
    final have = _loaded(streamId(doc.id));
    if (have != null) return have;
    final isPreview = await _makeRoom(asPreview);
    if (!asPreview) unawaited(store.saveLastPlayed('stream', doc.id));
    // The computer doesn't know this book: nothing is asked of it or told.
    final own = LocalBooks.owns(doc.id) ? local : null;
    KotobaApi? api() => own == null && app.isConnected ? app.api : null;
    // One fetch of the book's text.json serves both the chapters and the
    // read-along view's exact sentences.
    final saved = chunkStore != null && chunkStore!.hasBook(doc.id)
        ? chunkStore
        : null;
    // The text saved with the audio, else the library's copy of it.
    final texts = this.texts;
    // (Also while a download that just started doesn't have its own yet.)
    final savedText =
        saved != null && File(saved.bookTextPath(doc.id)).existsSync()
        ? saved
        : null;
    final useTexts = savedText == null && texts != null && texts.has(doc.id);
    final book = BookTextLoader(
      api: () => own == null ? _textApi() : null,
      docId: doc.id,
      cachePath:
          own?.bookTextPath(doc.id) ??
          (useTexts ? texts.bookTextPath(doc.id) : saved?.bookTextPath(doc.id)),
      savedChunks: savedText == null
          ? null
          : () => readTextSidecar(savedText.textChunksPath(doc.id)),
    );
    late final PlayerController c;
    PhoneVoiceSource? voice;
    final remote = ApiChunkSource(
      api: api,
      doc: doc,
      onTransportError: app.noteTransportError,
      onMoreText: () => c.moreText.value = true,
      book: book,
    );
    final parts = saved == null
        ? null
        : LocalFirstChunkSource(
            store: saved,
            docId: doc.id,
            remote: remote,
            book: book,
          );
    final text = ApiTextSource(
      api: api,
      docId: doc.id,
      doc: doc,
      words: true,
      book: book,
      cachePath:
          own?.chunksPath(doc.id) ??
          (useTexts ? texts.chunksPath(doc.id) : saved?.textChunksPath(doc.id)),
      preferApi: useTexts,
      localWords: (id) async {
        final v = voice;
        return v == null ? parts?.words(id) : v.words(id);
      },
    );
    final learning = own != null
        ? null
        : LearningModel(
            docId: doc.id,
            api: api,
            language: () {
              // The copy saved with the audio doesn't say what is learned.
              final d = c.knownDoc ?? doc;
              return app.learningLanguage(
                d.language == null ? texts?.doc(d.id) ?? d : d,
              );
            },
            textPath: _translated(doc.id, text.cachePath),
          );
    final voices = phoneVoices;
    if (voices != null) {
      voice = PhoneVoiceSource(
        inner: own != null ? TextOnlySource(book) : parts ?? remote,
        voices: voices,
        language: doc.language ?? texts?.doc(doc.id)?.language,
        texts: text.loadChunks,
        online: () => own == null && app.isConnected,
        innerWords: parts?.words,
        onSpoken: (id, words) => c.readAlong?.setWords(id, words),
        choice: own != null ? true : voices.choiceFor(doc.id),
        only: own != null,
      );
    }
    // While the book is open its saved audio isn't swapped for a new voice.
    final release = saved?.hold(doc.id);
    final backend =
        _streamFactory?.call(doc) ??
        JustAudioStreamBackend(
          docId: doc.id,
          source: voice ?? parts ?? remote,
          player: _streamPlayer?.call(),
        );
    c = PlayerController(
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
      syncer: own == null ? syncer : null,
      nowPlaying: own == null ? nowPlaying : null,
      onStartedPlaying: () => onStartedPlaying?.call(),
      autoRewindEnabled: () => app.autoRewind,
      shakeToExtendEnabled: () => app.shakeToExtend,
      accelerometer: _accelerometer,
      textSource: text,
      learning: learning,
      listening: learning == null
          ? null
          : LearnerListening(
              learning: learning,
              soundTaken: soundTaken(),
              settings: () => reading?.reading ?? const ReadingSettings(),
              onNoVoice: () {
                final r = reading;
                if (r == null) return;
                r.reading = r.reading.copyWith(bilingual: false);
                learning.noVoice = true;
              },
            ),
      knownDoc: doc,
      fetchDoc: () async => await api()?.getDoc(doc.id),
      beforeFirstPlay: asPreview ? () => _promote(c, 'stream', doc.id) : null,
      onClosed: release,
      preparedVoice: () => parts?.voice ?? remote.voice,
    );
    _install(c, asPreview: isPreview);
    if (waitForLoad) {
      await c.init();
    } else {
      // Its failures end up on the player (c.error); nothing to rethrow.
      unawaited(c.init().catchError((Object _) {}));
    }
    return c;
  }

  /// [showing]: the caller shows its page (see [takenOver]).
  @override
  Future<PlayerController?> openDoc(String docId, {bool showing = false}) =>
      showing ? _openDoc(docId) : _takeOver(() => _openDoc(docId));

  Future<PlayerController?> _openDoc(String docId) async {
    try {
      final own = local?.doc(docId);
      if (own != null) return await openStream(own);
      final cur = current;
      if (cur != null && cur.download.docId == docId && cur.download.isWhole) {
        return cur;
      }
      final saved = [...?downloadsFor?.call(docId)]
        ..sort((a, b) => b.downloadedAt.compareTo(a.downloadedAt));
      final whole = saved.where((d) => d.isWhole).firstOrNull;
      if (whole != null) return await open(whole);
      final doc =
          await _fetchDoc(docId) ??
          await chunkStore?.manifest(docId).then((m) => m?.toDoc());
      if (doc != null) return await openStream(doc);
      // Nothing of the whole book within reach: a file with some chapters.
      if (saved.isNotEmpty) return await open(saved.first);
      final text = texts?.doc(docId);
      return text == null ? null : await openStream(text);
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
    _watched?.removeListener(_onPlayState);
    _watched = null;
    _graceTimer?.cancel();
    final pv = preview;
    preview = null;
    unawaited(pv?.close());
    app.removeListener(_onAppChanged);
    _bookmarkPoll?.cancel();
    _releaseListen?.call();
    _releaseListen = null;
    nowPlaying.dispose();
    syncer.dispose();
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }
}
