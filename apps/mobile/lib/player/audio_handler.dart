import 'dart:async';

import 'package:audio_service/audio_service.dart';

import '../platform.dart';
import 'audio_backend.dart';
import 'player_controller.dart';
import 'player_host.dart';

/// Media notification / lock screen / headset-button bridge. All the real
/// behaviour lives in [PlayerController]; this only mirrors its state into the
/// OS media session and forwards the session's commands.
class KotobaAudioHandler extends BaseAudioHandler implements MediaSession {
  PlayerController? _c;
  String? _lastTitle;
  int _lastDurationMs = 0;
  bool? _lastPlaying;
  double? _lastSpeed;
  AudioProcessingState? _lastProcessing;
  bool? _lastChapters;
  int _publishedMs = 0;
  final Stopwatch _since = Stopwatch();

  /// Finds the cover of a book as a local file URI (null: no cover art).
  final Future<Uri?> Function(String docId)? coverArt;
  Uri? _art;
  String? _artDoc;

  KotobaAudioHandler({
    this.coverArt,
    this.resumeWait = const Duration(seconds: 15),
  });

  /// Opens the last played book and starts it (see [PlayerHost.resumeLast]).
  /// Set by the app layer once its state is loaded; a play command that
  /// arrives earlier (media button starting the process) waits for it.
  Future<bool> Function()? _resume;
  final _resumeReady = Completer<void>();
  final Duration resumeWait;
  Future<bool>? _resuming;

  /// The book to offer on the Android 11+ media resumption card: its
  /// docId and title (null: nothing played yet / not resumable). Set by the
  /// app layer next to [resumeLast].
  Future<({String id, String docId, String title})?> Function()? lastBook;

  set resumeLast(Future<bool> Function()? f) {
    _resume = f;
    if (f != null && !_resumeReady.isCompleted) _resumeReady.complete();
  }

  Future<void> _playOrResume() async {
    final c = _c;
    if (c != null) return c.play();
    if (_resume == null) {
      await _resumeReady.future.timeout(resumeWait, onTimeout: () {});
    }
    if (_c != null) return _c!.play(); // attached while waiting
    final f = _resume;
    if (f == null) return;
    await (_resuming ??= f().whenComplete(() => _resuming = null));
  }

  static Future<KotobaAudioHandler> init({
    Future<Uri?> Function(String docId)? coverArt,
  }) async {
    final h = await AudioService.init(
      builder: () => KotobaAudioHandler(coverArt: coverArt),
      config: const AudioServiceConfig(
        androidNotificationChannelId: 'app.kotoba.companion.playback',
        androidNotificationChannelName: 'Kotoba playback',
        androidNotificationIcon: 'drawable/ic_stat_kotoba',
      ),
    );
    await separateMediaKeys();
    return h;
  }

  @override
  void attach(PlayerController? controller) {
    // Again here: a media button may have started the app before it had a
    // window to ask from.
    if (controller != null) unawaited(separateMediaKeys());
    _c?.removeListener(_sync);
    _c = controller;
    _art = _artDoc = null;
    _lastTitle = _lastPlaying = _lastSpeed = _lastProcessing = _lastChapters =
        null;
    if (controller == null) {
      playbackState.add(
        PlaybackState(processingState: AudioProcessingState.idle),
      );
      mediaItem.add(null);
      return;
    }
    controller.addListener(_sync);
    _sync();
  }

  AudioProcessingState _processing(PlayerController c) {
    if (c.error != null) return AudioProcessingState.error;
    switch (c.state) {
      case BackendState.idle:
        return AudioProcessingState.idle;
      case BackendState.loading:
        return AudioProcessingState.loading;
      case BackendState.ready:
        return AudioProcessingState.ready;
      case BackendState.completed:
        return AudioProcessingState.completed;
    }
  }

  void _sync() {
    final c = _c;
    if (c == null) return;
    final title = c.chapterTitle;
    _resolveArt(c.download.docId);
    // A streamed book's length is an estimate until its audio is there: the
    // system's bar is as long as it said last.
    final longer = (c.durationMs - _lastDurationMs).abs() >= 1000;
    if (title != _lastTitle || longer || mediaItem.value == null) {
      _lastTitle = title;
      _lastDurationMs = c.durationMs;
      mediaItem.add(
        MediaItem(
          id: c.download.exportId,
          title: c.download.docTitle,
          album: 'Kotoba',
          artist: title,
          artUri: _art,
          duration: c.durationMs > 0
              ? Duration(milliseconds: c.durationMs)
              : null,
        ),
      );
    }
    final processing = _processing(c);
    // Its bar stands still in a pause between two sentences.
    final speed = (c.listening?.inGap ?? false) ? 0.0 : c.heardSpeed;
    // The system extrapolates the position while playing, so only republish on
    // state changes or when the real position strays (seek, chapter jump).
    final expected =
        _publishedMs +
        (c.playing
            ? (_since.elapsedMilliseconds * (_lastSpeed ?? 1)).round()
            : 0);
    final drifted = (c.positionMs - expected).abs() > 1500;
    if (c.playing == _lastPlaying &&
        speed == _lastSpeed &&
        processing == _lastProcessing &&
        c.hasChapters == _lastChapters &&
        !drifted) {
      return;
    }
    _lastPlaying = c.playing;
    _lastSpeed = speed;
    _lastProcessing = processing;
    _lastChapters = c.hasChapters;
    _publishedMs = c.positionMs;
    _since
      ..reset()
      ..start();
    final chapters = c.hasChapters;
    playbackState.add(
      PlaybackState(
        controls: [
          if (chapters) MediaControl.skipToPrevious,
          MediaControl.rewind,
          if (c.playing) MediaControl.pause else MediaControl.play,
          MediaControl.fastForward,
          if (chapters) MediaControl.skipToNext,
        ],
        systemActions: const {
          MediaAction.seek,
          MediaAction.rewind,
          MediaAction.fastForward,
          MediaAction.skipToNext,
          MediaAction.skipToPrevious,
        },
        androidCompactActionIndices: chapters
            ? const [1, 2, 3]
            : const [0, 1, 2],
        processingState: processing,
        playing: c.playing,
        updatePosition: Duration(milliseconds: c.positionMs),
        speed: speed,
      ),
    );
  }

  /// Looks the cover up once per book; the notification gets it as soon as
  /// it is there (the media item is republished).
  void _resolveArt(String docId) {
    final f = coverArt;
    if (f == null || _artDoc == docId) return;
    _artDoc = docId;
    _art = null;
    unawaited(
      f(docId).then((uri) {
        if (uri == null || _artDoc != docId || _c?.download.docId != docId) {
          return;
        }
        _art = uri;
        _lastTitle = null; // forces the media item out again
        _sync();
      }),
    );
  }

  /// The system browses the "recent" root for the resumption card: one
  /// playable item, the last book; tapping play reaches [playFromMediaId].
  @override
  Future<List<MediaItem>> getChildren(
    String parentMediaId, [
    Map<String, dynamic>? options,
  ]) async {
    if (parentMediaId != AudioService.recentRootId) return const [];
    try {
      final b = await lastBook?.call();
      if (b == null) return const [];
      Uri? art;
      try {
        art = await coverArt?.call(b.docId);
      } catch (_) {}
      return [
        MediaItem(
          id: b.id,
          title: b.title,
          album: 'Kotoba',
          artUri: art,
          playable: true,
        ),
      ];
    } catch (_) {
      return const [];
    }
  }

  @override
  Future<void> play() => _playOrResume();
  @override
  Future<void> prepare() => _playOrResume();
  @override
  Future<void> playFromMediaId(
    String mediaId, [
    Map<String, dynamic>? extras,
  ]) => _playOrResume();
  @override
  Future<void> pause() async => _c?.pause();
  @override
  Future<void> seek(Duration position) async =>
      _c?.seekTo(position.inMilliseconds);
  // The notification, lock-screen and Bluetooth skip actions all land here;
  // the controller reads the current skip settings at each call, so the
  // config's fixed intervals (unused, these are overridden) don't matter.
  @override
  Future<void> fastForward() async => _c?.forward();
  @override
  Future<void> rewind() async => _c?.rewind();
  @override
  Future<void> skipToNext() async => _c?.nextChapter();
  @override
  Future<void> skipToPrevious() async => _c?.previousChapter();
  @override
  Future<void> setSpeed(double speed) async => _c?.setSpeed(speed);

  @override
  Future<void> stop() async {
    final c = _c;
    if (c != null) {
      await c.pause();
      c.onBackground();
    }
    await super.stop();
  }
}
