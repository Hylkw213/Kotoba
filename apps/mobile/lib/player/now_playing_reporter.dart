import 'dart:async';

import '../protocol/kotoba_api.dart';

/// What the phone is playing right now (the body of
/// `PUT /api/phone/now-playing`, so the desktop can show "Playing on your
/// phone").
class NowPlaying {
  const NowPlaying({
    required this.docId,
    required this.exportId,
    required this.title,
    required this.chapterTitle,
    required this.playing,
    required this.positionMs,
    required this.durationMs,
    required this.speed,
    required this.sentenceId,
    this.offsetS,
  });

  final String docId;
  final String? exportId;
  final String? title;
  final String? chapterTitle;
  final bool playing;
  final int positionMs;
  final int? durationMs;
  final double speed;

  /// The sentence position sync would push; null when unknown.
  final String? sentenceId;

  /// Offset into that sentence's chunk, seconds (position sync's
  /// `position_offset_s`); null when unknown.
  final double? offsetS;

  Map<String, Object?> toJson() => {
    'doc_id': docId,
    'export_id': exportId,
    'title': title,
    'chapter_title': chapterTitle,
    'playing': playing,
    'position_ms': positionMs,
    'duration_ms': durationMs,
    'speed': speed,
    'sentence_id': sentenceId,
    'offset_s': offsetS,
  };
}

typedef PeriodicFactory =
    Timer Function(Duration every, void Function(Timer) tick);

/// Tells the desktop what is playing. Fire and forget: never throws, never
/// waits for playback, does nothing while no desktop is connected. At most one
/// request is in flight; whatever happened meanwhile collapses into the latest
/// state. One instance is shared by all controllers (a book switch is a
/// close followed by an open; the DELETE and the new PUT collapse into the PUT).
class NowPlayingReporter {
  NowPlayingReporter({
    required this.api,
    this.heartbeat = const Duration(seconds: 25),
    this.requestTimeout = const Duration(seconds: 5),
    this.deviceName,
    PeriodicFactory? periodic,
  }) : _periodic = periodic ?? Timer.periodic;

  /// The connected api, or null when offline.
  final KotobaApi? Function() api;

  /// The phone's current name, sent with every report so the desktop shows it
  /// even when it paired under an older one.
  final String? Function()? deviceName;

  /// How often while playing. The desktop forgets a phone it hasn't heard
  /// for 60 s, and counts on by itself in between; each one wakes the radio.
  final Duration heartbeat;
  final Duration requestTimeout;
  final PeriodicFactory _periodic;

  Object? _owner;
  NowPlaying? Function()? _read;
  Timer? _timer;

  bool _inFlight = false;
  bool _dirty = false;

  /// A state change worth reporting right away. [owner] identifies the
  /// reporting controller; [read] returns its current state (null: nothing to
  /// report). A new owner replaces the previous one.
  void report(Object owner, NowPlaying? Function() read) {
    _owner = owner;
    _read = read;
    _send();
  }

  /// The [owner] stopped (closed / book unloaded). Ignored when another
  /// controller has taken over since.
  void clear(Object owner) {
    if (!identical(_owner, owner)) return;
    _owner = null;
    _read = null;
    _stopTimer();
    _send();
  }

  /// The desktop connection (re)established: catch it up.
  void onConnected() {
    if (_read != null) _send();
  }

  void dispose() {
    _stopTimer();
    _owner = null;
    _read = null;
  }

  void _send() {
    // Sample at request time, not event time, so the latest state wins.
    _dirty = true;
    final s = _read?.call();
    if (s != null && s.playing) {
      _timer ??= _periodic(heartbeat, (_) => _beat());
    } else {
      _stopTimer();
    }
    if (!_inFlight) unawaited(_drain());
  }

  void _beat() {
    final s = _read?.call();
    if (s == null || !s.playing) {
      _stopTimer();
      return;
    }
    _send();
  }

  void _stopTimer() {
    _timer?.cancel();
    _timer = null;
  }

  Future<void> _drain() async {
    _inFlight = true;
    try {
      while (_dirty) {
        _dirty = false;
        final a = api();
        if (a == null) continue; // offline: onConnected() catches up
        NowPlaying? s;
        try {
          s = _read?.call();
          if (s == null) {
            await a.clearNowPlaying().timeout(requestTimeout);
          } else {
            final name = deviceName?.call()?.trim();
            await a
                .putNowPlaying({
                  ...s.toJson(),
                  if (name != null && name.isNotEmpty) 'device_name': name,
                })
                .timeout(requestTimeout);
          }
        } catch (_) {
          // Best effort: the next event or heartbeat tries again.
        }
      }
    } finally {
      _inFlight = false;
    }
  }
}
