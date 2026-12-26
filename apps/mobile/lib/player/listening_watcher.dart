import 'dart:async';

import 'package:flutter/widgets.dart';

import '../logic/uuid.dart';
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
      newId: newId ?? uuid4,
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
        speed: c.movingSpeed,
      ),
      _now(),
    );
  }
}
