import 'dart:async';

/// At most [max] books transfer parts to the phone at once; the rest wait
/// in line, first come first served. A book holds its slot while it has
/// parts to fetch and gives it back when it has nothing left to fetch for
/// now (the computer is still preparing the rest), is paused, stopped or
/// loses the connection, so a book waiting on the computer never blocks one
/// whose parts are ready.
class TransferSlots {
  TransferSlots({this.max = 4});

  final int max;
  final _holders = <Object>{};
  final _waiting = <Object, Completer<void>>{}; // insertion order = the line

  /// Whether [owner] holds a slot.
  bool holds(Object owner) => _holders.contains(owner);

  /// 1-based place in line, or null when [owner] isn't waiting.
  int? placeInLine(Object owner) {
    var i = 0;
    for (final o in _waiting.keys) {
      i++;
      if (identical(o, owner)) return i;
    }
    return null;
  }

  int get active => _holders.length;
  int get queued => _waiting.length;

  /// Completes once [owner] holds a slot, or when it is [release]d while
  /// still in line (the caller checks why it woke).
  Future<void> acquire(Object owner) {
    if (_holders.contains(owner)) return Future.value();
    final w = _waiting[owner];
    if (w != null) return w.future;
    if (_holders.length < max && _waiting.isEmpty) {
      _holders.add(owner);
      return Future.value();
    }
    final c = _waiting[owner] = Completer<void>();
    return c.future;
  }

  /// Gives [owner]'s slot back (or takes it out of the line) and lets the
  /// next book in line start.
  void release(Object owner) {
    final w = _waiting.remove(owner);
    if (w != null && !w.isCompleted) w.complete();
    if (_holders.remove(owner) || w != null) _promote();
  }

  void _promote() {
    while (_holders.length < max && _waiting.isNotEmpty) {
      final next = _waiting.keys.first;
      final c = _waiting.remove(next)!;
      _holders.add(next);
      if (!c.isCompleted) c.complete();
    }
  }
}
