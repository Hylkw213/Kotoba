import '../player/player_controller.dart';

/// What the Connect layer needs from the player host (a fake in tests).
abstract class ConnectPlayer {
  /// The loaded book's controller, null when nothing is loaded.
  PlayerController? get current;

  /// Loads [docId]: its downloaded export when the phone has one (newest),
  /// else a stream of it from the desktop. Null when neither is possible.
  Future<PlayerController?> openDoc(String docId);

  /// Pause and unload the player.
  Future<void> close();

  /// Reopens the last played book and starts it; false when there is none.
  Future<bool> resumeLast();
}
