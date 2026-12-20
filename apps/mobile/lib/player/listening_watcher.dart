import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/widgets.dart';

import '../state/listening_repository.dart';
import 'audio_backend.dart';
import 'logic/listening_session.dart';
import 'player_controller.dart';
import 'player_host.dart';

/// Watches the [PlayerHost]'s current book and feeds it to a
/// [ListeningSessionTracker] that records into [repository]. It only
/// observes: the player itself is untouched. A sleep timer pauses through
/// the ordinary pause path, so its session ends like any other pause.
class ListeningWatcher with WidgetsBindingObserver {
  ListeningWatcher({
    required this.host,
    required this.repository,
    required String? Function() deviceId,
    String Function()? newId,
    DateTime Function()? now,
    this.interval = const Duration(seconds: 5),
  }) : _now = now ?? DateTime.now {
    tracker = ListeningSessionTracker(
      newId: newId ?? _uuid4,
      deviceId: deviceId,
      onSession: repository.record,
    );
  }

  final PlayerHost host;
  final ListeningRepository repository;
  final Duration interval;
  final DateTime Function() _now;
  late final ListeningSessionTracker tracker;

  PlayerController? _attached;
  Timer? _timer;

  /// Starts watching; [observeLifecycle] is off in tests.
  void start({bool observeLifecycle = true}) {
    host.addListener(_onHost);
    if (observeLifecycle) WidgetsBinding.instance.addObserver(this);
    _onHost();
  }

  void dispose() {
    host.removeListener(_onHost);
    WidgetsBinding.instance.removeObserver(this);
    _detach();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.paused) tracker.flushNow(_now());
    if (state == AppLifecycleState.detached) tracker.endNow(_now());
  }

  void _onHost() {
    final c = host.current;
    if (identical(c, _attached)) return;
    _detach();
    if (c == null) return;
    _attached = c;
    c.addListener(_sample);
    _sample();
  }

  void _detach() {
    final c = _attached;
    _attached = null;
    _timer?.cancel();
    _timer = null;
    if (c == null) return;
    c.removeListener(_sample);
    tracker.endNow(_now()); // book closed or switched
  }

  void _sample() {
    final c = _attached;
    if (c == null) return;
    // The periodic sample only matters while playing (a paused book's
    // session is already closed by the sample its pause triggered).
    if (c.playing) {
      _timer ??= Timer.periodic(interval, (_) => _sample());
    } else {
      _timer?.cancel();
      _timer = null;
    }
    tracker.update(
      SessionSample(
        docId: c.download.docId,
        playing: c.playing,
        // The end of a file with some chapters is not the end of the book.
        ended: c.state == BackendState.completed && c.download.isWhole,
        sentenceId: c.snapshot?.sentenceId,
        speed: c.speed,
      ),
      _now(),
    );
  }
}

String _uuid4() {
  final r = math.Random.secure();
  final b = List<int>.generate(16, (_) => r.nextInt(256));
  b[6] = (b[6] & 0x0f) | 0x40;
  b[8] = (b[8] & 0x3f) | 0x80;
  String h(int i) => b[i].toRadixString(16).padLeft(2, '0');
  return '${h(0)}${h(1)}${h(2)}${h(3)}-${h(4)}${h(5)}-${h(6)}${h(7)}-'
      '${h(8)}${h(9)}-${h(10)}${h(11)}${h(12)}${h(13)}${h(14)}${h(15)}';
}
