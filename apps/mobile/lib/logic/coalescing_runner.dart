import 'dart:async';

/// Runs a sync pass at most once at a time. A [run] while one is going
/// doesn't start another: it marks that one to go round once more when it
/// ends (so nothing asked for meanwhile is missed) and returns its future.
///
/// [pass] does one round and returns false to stop early (offline, or the
/// desktop refused), which also drops a pending extra round. A pass that
/// can tell at once (offline) returns a plain bool, so it ends before the
/// next [run] instead of swallowing it.
class CoalescingRunner {
  CoalescingRunner(this.pass);

  final FutureOr<bool> Function() pass;

  // A flag apart from the future: a pass that stops before its first await
  // ends before `run` has stored its future.
  bool _busy = false;
  bool _again = false;
  Future<void>? _running;

  bool get isRunning => _busy;

  Future<void> run() {
    if (_busy) {
      _again = true;
      return _running!;
    }
    _busy = true;
    return _running = _loop();
  }

  Future<void> _loop() async {
    try {
      do {
        _again = false;
        final ok = pass();
        if (!(ok is Future<bool> ? await ok : ok)) return;
      } while (_again);
    } finally {
      _busy = false;
    }
  }
}
