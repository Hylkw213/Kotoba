import 'dart:async';
import 'dart:convert';
import 'dart:math' as math;

import 'package:flutter/foundation.dart';

import '../protocol/kotoba_api.dart';
import '../state/app_state.dart';
import '../state/local_books.dart';
import 'command_executor.dart';
import 'connect_player.dart';
import 'models.dart';
import 'sse_parser.dart';

/// The phone's side of Kotoba Connect (docs/kotoba-connect.md): keeps
/// `GET /api/phone/remote` open while connected to the desktop, runs its
/// commands on the player, remembers the desktop's playback state, and does
/// the one-player rule and transfers.
class ConnectService extends ChangeNotifier {
  ConnectService({
    required this.api,
    required this.isConnected,
    required this.player,
    this.connectionChanges,
    this.desktopName,
    this.deviceName,
    this.resendState,
    this.onBookmarksChanged,
    this.onReferenceChanged,
    this.onLearningChanged,
    this.bookmarkDebounce = const Duration(milliseconds: 500),
    this.ownDeviceId,
    this.onPositionChanged,
    this.positionThrottle = const Duration(seconds: 10),
    this.backoffMin = const Duration(seconds: 1),
    this.backoffMax = const Duration(seconds: 30),
    Future<void> Function(Duration)? delay,
    DateTime Function()? now,
  }) : _delay = delay ?? Future<void>.delayed,
       _now = now ?? DateTime.now {
    executor = CommandExecutor(player, onOpen: _open);
  }

  /// Wired to the app's connection state and the pairing's desktop name.
  factory ConnectService.forApp({
    required AppState app,
    required ConnectPlayer player,
    void Function()? resendState,
    void Function()? onBookmarksChanged,
    void Function(String docId)? onReferenceChanged,
    void Function()? onLearningChanged,
    void Function()? onPositionChanged,
  }) => ConnectService(
    api: () => app.isConnected ? app.api : null,
    isConnected: () => app.isConnected,
    connectionChanges: app,
    desktopName: () => app.desktop?.name,
    player: player,
    deviceName: () => app.deviceName,
    resendState: resendState,
    onBookmarksChanged: onBookmarksChanged,
    onReferenceChanged: onReferenceChanged,
    onLearningChanged: onLearningChanged,
    ownDeviceId: () => app.credentials?.deviceId,
    onPositionChanged: onPositionChanged,
  );

  final KotobaApi? Function() api;
  final bool Function() isConnected;
  final ConnectPlayer player;
  final Listenable? connectionChanges;
  final String? Function()? desktopName;

  /// The phone's current name, sent on the remote stream so the desktop shows
  /// it rather than the name stored at pairing.
  final String? Function()? deviceName;

  /// A book on the computer got another translation, more of it, or none.
  final void Function(String docId)? onReferenceChanged;

  /// A book was put in Learning, or taken out of it.
  final void Function()? onLearningChanged;

  /// Re-sends the phone's playback state to the desktop (forced). Called when
  /// the remote stream opens (the desktop may have restarted and forgotten
  /// everything) and after every command.
  final void Function()? resendState;

  /// Called (debounced by [bookmarkDebounce]) when the desktop reports a
  /// bookmark change: the app pulls bookmarks.
  final void Function()? onBookmarksChanged;
  final Duration bookmarkDebounce;
  Timer? _bookmarkTimer;

  /// This phone's device id: its own position pushes come back on the
  /// stream too (`doc.position` with its `device_id`) and are skipped.
  final String? Function()? ownDeviceId;

  /// Called when another device (the computer) moved a book's place, at most
  /// once per [positionThrottle]: the Library reloads, so its Continue card
  /// follows (#246). A computer that is being listened to saves its place
  /// every few seconds.
  final void Function()? onPositionChanged;
  final Duration positionThrottle;
  Timer? _positionTimer;
  bool _positionPending = false;
  final Duration backoffMin;
  final Duration backoffMax;
  final Future<void> Function(Duration) _delay;
  final DateTime Function() _now;
  late final CommandExecutor executor;

  PlaybackState? _desktop;
  DateTime? _desktopAt;
  bool _streamUp = false;
  String? _message;
  bool _started = false;
  bool _disposed = false;
  bool _running = false;
  int _gen = 0;
  StreamSubscription<SseEvent>? _sub;
  Completer<void>? _done;

  /// The desktop's last reported state (null: nothing loaded / unknown).
  PlaybackState? get desktop => _desktop;

  /// The remote stream is open: the desktop can be controlled and its state
  /// is current.
  bool get streamUp => _streamUp;

  /// A short quiet message for the UI ("Desktop not connected"), or null.
  String? get message => _message;

  /// Pairing name of the desktop for labels.
  String get desktopLabel {
    final n = desktopName?.call()?.trim();
    if (n != null && n.isNotEmpty) return n;
    final d = _desktop?.deviceName?.trim();
    return d != null && d.isNotEmpty ? d : 'Computer';
  }

  /// The desktop position now: its last report advanced by the time since,
  /// at its speed, while it plays.
  int desktopPositionMs() {
    final d = _desktop;
    if (d == null) return 0;
    var ms = d.positionMs;
    if (d.playing && _desktopAt != null) {
      final el = _now().difference(_desktopAt!).inMilliseconds;
      ms += (el * d.speed).round();
    }
    final dur = d.durationMs;
    if (dur != null && dur > 0) ms = math.min(ms, dur);
    return math.max(0, ms);
  }

  /// Whether the bar for the desktop's session should show: the stream is up
  /// and the desktop has a book loaded.
  bool get hasDesktopSession => _streamUp && _desktop != null;

  DateTime? _phonePlayedAt;
  DateTime? _desktopPlayedAt;

  /// The desktop is the active device (Spotify's "Playing/Paused on X"): it
  /// has a book loaded and it plays, or neither device plays and it played
  /// most recently (local receipt time; a tie goes to the phone). The phone
  /// playing always wins. Drives the desktop bar and hides the phone's own
  /// paused mini player.
  bool get desktopActive {
    final d = _desktop;
    if (!_streamUp || d == null) return false;
    final mine = player.current;
    if (mine?.playing ?? false) return false;
    if (d.playing || mine == null) return true;
    final dt = _desktopPlayedAt;
    if (dt == null) return false;
    final pt = _phonePlayedAt;
    return pt == null || dt.isAfter(pt);
  }

  void start() {
    if (_started) return;
    _started = true;
    connectionChanges?.addListener(_check);
    _check();
  }

  void _check() {
    if (_disposed || !_started) return;
    if (isConnected()) {
      if (!_running) unawaited(_run());
    } else {
      _stop();
    }
  }

  void _stop() {
    _gen++;
    _running = false;
    // Cancelling while the stream is still connecting makes the cancel
    // future carry the connect failure ("No connection from the desktop");
    // nobody awaits it here, so it must not surface as an uncaught error.
    _sub?.cancel().ignore();
    _sub = null;
    final d = _done;
    if (d != null && !d.isCompleted) d.complete();
    _done = null;
    if (_streamUp || _desktop != null) {
      _streamUp = false;
      _desktop = null;
      notifyListeners();
    }
  }

  Future<void> _run() async {
    final gen = ++_gen;
    _running = true;
    var backoff = backoffMin;
    while (!_disposed && gen == _gen) {
      final a = api();
      if (a == null) break;
      final done = Completer<void>();
      _done = done;
      try {
        _sub = a
            .remoteEvents(
              deviceName: deviceName?.call(),
              onOpen: () {
                if (gen != _gen) return;
                backoff = backoffMin;
                _streamUp = true;
                notifyListeners();
                // The desktop's memory may be empty (restart): re-report.
                resendState?.call();
              },
            )
            .listen(
              _onEvent,
              onError: (Object _) {
                if (!done.isCompleted) done.complete();
              },
              onDone: () {
                if (!done.isCompleted) done.complete();
              },
              cancelOnError: true,
            );
        await done.future;
      } catch (_) {}
      if (gen != _gen) return; // superseded; the new loop owns the state
      try {
        await _sub?.cancel();
      } catch (_) {}
      _sub = null;
      if (_streamUp || _desktop != null) {
        _streamUp = false;
        _desktop = null;
        notifyListeners();
      }
      await _delay(backoff);
      backoff = Duration(
        milliseconds: math.min(
          backoffMax.inMilliseconds,
          backoff.inMilliseconds * 2,
        ),
      );
    }
    if (gen == _gen) _running = false;
  }

  void _onEvent(SseEvent e) {
    Object? j;
    try {
      j = e.data.isEmpty ? null : jsonDecode(e.data);
    } catch (_) {
      return;
    }
    switch (e.event) {
      case 'command':
        final cmd = RemoteCommand.fromJson(j);
        if (cmd != null) {
          unawaited(
            executor.execute(cmd).whenComplete(() {
              if (!_disposed) resendState?.call();
            }),
          );
        }
      case 'desktop_now_playing':
        _desktop = PlaybackState.fromJson(j);
        _desktopAt = _now();
        // A stale "playing" report arriving while the phone plays must not
        // make the desktop the last-active device.
        if (_desktop?.playing == true && !(player.current?.playing ?? false)) {
          _desktopPlayedAt = _desktopAt;
        }
        notifyListeners();
      case 'bookmarks.changed':
        _bookmarkTimer?.cancel();
        _bookmarkTimer = Timer(bookmarkDebounce, () {
          if (!_disposed) onBookmarksChanged?.call();
        });
      case 'reference.changed':
        final id = changedReference(j);
        if (id != null) onReferenceChanged?.call(id);
      case 'doc.learning':
        onLearningChanged?.call();
      case 'doc.position':
        final from = j is Map ? j['device_id'] : null;
        if (from != null && from == ownDeviceId?.call()) return;
        _positionChanged();
    }
  }

  /// The book whose translation has another text; null for a mere step of
  /// the progress.
  @visibleForTesting
  static String? changedReference(Object? data) => switch (data) {
    {'doc_id': final String id, 'text_changed': true} => id,
    _ => null,
  };

  /// The first change reloads at once; more within [positionThrottle] make
  /// one more reload when it is over.
  void _positionChanged() {
    if (_positionTimer != null) {
      _positionPending = true;
      return;
    }
    onPositionChanged?.call();
    _positionTimer = Timer(positionThrottle, () {
      _positionTimer = null;
      if (_positionPending && !_disposed) {
        _positionPending = false;
        _positionChanged();
      }
    });
  }

  // ---- sending to the desktop --------------------------------------------

  /// POSTs a command to the desktop's player. False (with a quiet [message])
  /// when the desktop cannot be reached.
  Future<bool> sendToDesktop(Map<String, Object?> command) async {
    final a = api();
    if (a == null) {
      _say('Computer not connected');
      return false;
    }
    try {
      await a.postDesktopCommand(command);
      if (_message != null) _say(null);
      return true;
    } catch (_) {
      _say('Computer not connected');
      return false;
    }
  }

  void _say(String? m) {
    if (_message == m) return;
    _message = m;
    notifyListeners();
  }

  void clearMessage() => _say(null);

  /// One player at a time: the phone started playing; if the desktop was
  /// playing, pause it.
  void phoneStartedPlaying() {
    _phonePlayedAt = _now();
    notifyListeners();
    if (_desktop?.playing == true) {
      unawaited(sendToDesktop({'action': 'pause'}));
    }
  }

  /// Transfer there: pause here, start the same spot on the desktop. The
  /// local player stays loaded (paused).
  Future<bool> transferToDesktop() async {
    final c = player.current;
    if (c == null || LocalBooks.owns(c.download.docId)) return false;
    final wasPlaying = c.playing;
    await c.pause();
    final s = c.snapshot;
    final ok = await sendToDesktop({
      'action': 'open',
      'doc_id': c.download.docId,
      'sentence_id': s?.sentenceId,
      'offset_s': s?.offsetS,
      'autoplay': true,
    });
    if (!ok && wasPlaying) await c.play(); // nobody took it: keep going
    return ok;
  }

  /// Transfer here ("Play here" / pick this phone): pause the desktop, load
  /// its book at its spot and play.
  Future<bool> playHere() async {
    final d = _desktop;
    if (d == null) return false;
    await sendToDesktop({'action': 'pause'}); // best effort
    final ok = await _openAt(
      docId: d.docId,
      sentenceId: d.sentenceId,
      offsetS: d.offsetS,
      positionMs: d.positionMs,
      exportId: d.exportId,
      autoplay: true,
    );
    if (!ok) _say('Could not open this book here');
    return ok;
  }

  Future<bool> _open(RemoteCommand cmd) {
    final id = cmd.docId;
    if (id == null) return Future.value(false);
    return _openAt(
      docId: id,
      sentenceId: cmd.sentenceId,
      offsetS: cmd.offsetS,
      autoplay: cmd.autoplay,
    );
  }

  /// Loads [docId] (its download when there is one, else a stream) at
  /// [sentenceId] + [offsetS]. Without a sentence, falls back to
  /// [positionMs] when this phone runs the very same export, else to
  /// wherever the book resumes by itself (saved / desktop position).
  Future<bool> _openAt({
    required String docId,
    String? sentenceId,
    double? offsetS,
    int? positionMs,
    String? exportId,
    required bool autoplay,
  }) async {
    var c = player.current;
    if (c == null || c.download.docId != docId || !c.reaches(sentenceId)) {
      c = await player.openDoc(docId);
    }
    if (c == null || c.error != null) return false;
    int? ms;
    if (sentenceId != null) {
      ms = c.map?.msForSentenceOrNext(sentenceId, offsetS ?? 0);
    }
    if (ms == null &&
        positionMs != null &&
        exportId != null &&
        c.download.exportId == exportId) {
      ms = positionMs;
    }
    if (ms != null) await c.seekTo(ms);
    if (autoplay) await c.play();
    return true;
  }

  @override
  void dispose() {
    _disposed = true;
    _bookmarkTimer?.cancel();
    _positionTimer?.cancel();
    connectionChanges?.removeListener(_check);
    _stop();
    super.dispose();
  }
}
