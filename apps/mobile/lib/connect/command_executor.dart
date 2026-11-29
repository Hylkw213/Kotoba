import 'dart:async';

import '../player/logic/speed.dart';
import '../player/player_controller.dart';
import 'connect_player.dart';
import 'models.dart';

/// Runs a [RemoteCommand] from the desktop on the phone's player. Commands
/// run one at a time in arrival order (an `open` must finish before the
/// `play` behind it), and never throw: a command that cannot run (nothing
/// loaded, book unavailable) is dropped.
class CommandExecutor {
  CommandExecutor(this.player, {this.onOpen});

  final ConnectPlayer player;

  /// Handles `open` (the service owns the load-at-position logic, shared with
  /// "Play here"). Returns whether the book was opened.
  final Future<bool> Function(RemoteCommand cmd)? onOpen;

  Future<void> _tail = Future<void>.value();
  final _seen = <String>[];

  /// Queues [cmd]; completes when it has run.
  Future<void> execute(RemoteCommand cmd) {
    final id = cmd.id;
    if (id != null) {
      if (_seen.contains(id)) return Future<void>.value(); // replayed
      _seen.add(id);
      if (_seen.length > 32) _seen.removeAt(0);
    }
    final r = _tail.then((_) => _run(cmd));
    _tail = r.then<void>((_) {}, onError: (Object _) {});
    return r.then<void>((_) {}, onError: (Object _) {});
  }

  Future<void> _run(RemoteCommand cmd) async {
    switch (cmd.action) {
      case CommandAction.open:
        await onOpen?.call(cmd);
        return;
      case CommandAction.stop:
        await player.close();
        return;
      case CommandAction.play:
      case CommandAction.toggle:
        var c = player.current;
        if (c == null) {
          // Nothing loaded (e.g. the app was started by the desktop): pick
          // the last book up again.
          if (!await player.resumeLast()) return;
          return;
        }
        if (cmd.action == CommandAction.play) {
          await c.play();
        } else {
          await c.togglePlay();
        }
        return;
      default:
        final c = player.current;
        if (c == null) return;
        await _control(c, cmd);
    }
  }

  Future<void> _control(PlayerController c, RemoteCommand cmd) async {
    switch (cmd.action) {
      case CommandAction.pause:
        await c.pause();
      case CommandAction.seek:
        final ms = cmd.positionMs;
        if (ms != null) await c.seekTo(ms);
      case CommandAction.skip:
        final d = cmd.deltaMs;
        if (d != null) await c.skipBy(Duration(milliseconds: d));
      case CommandAction.chapter:
        final d = cmd.delta;
        if (d == null || d == 0) return;
        if (d > 0) {
          await c.nextChapter();
        } else {
          await c.previousChapter();
        }
      case CommandAction.speed:
        final v = cmd.speed;
        if (v != null && v >= speedMin && v <= speedMax) {
          await c.setSpeed(snapSpeed(v));
        }
      default:
        return;
    }
  }
}
