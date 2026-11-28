// Shapes of docs/kotoba-connect.md.

/// What a device reports about itself (the desktop's `PlaybackState`).
class PlaybackState {
  const PlaybackState({
    required this.docId,
    this.exportId,
    this.title,
    this.chapterTitle,
    this.playing = false,
    this.positionMs = 0,
    this.durationMs,
    this.speed = 1.0,
    this.sentenceId,
    this.offsetS,
    this.deviceName,
  });

  final String docId;
  final String? exportId;
  final String? title;
  final String? chapterTitle;
  final bool playing;
  final int positionMs;
  final int? durationMs;
  final double speed;
  final String? sentenceId;
  final double? offsetS;
  final String? deviceName;

  /// Null for `null` or a state with no book loaded.
  static PlaybackState? fromJson(Object? j) {
    if (j is! Map) return null;
    final doc = j['doc_id'];
    if (doc is! String || doc.isEmpty) return null;
    return PlaybackState(
      docId: doc,
      exportId: j['export_id'] as String?,
      title: j['title'] as String?,
      chapterTitle: j['chapter_title'] as String?,
      playing: j['playing'] == true,
      positionMs: (j['position_ms'] as num?)?.round() ?? 0,
      durationMs: (j['duration_ms'] as num?)?.round(),
      speed: (j['speed'] as num?)?.toDouble() ?? 1.0,
      sentenceId: j['sentence_id'] as String?,
      offsetS: (j['offset_s'] as num?)?.toDouble(),
      deviceName: j['device_name'] as String?,
    );
  }
}

enum CommandAction {
  play,
  pause,
  toggle,
  seek,
  skip,
  chapter,
  speed,
  stop,
  open,
}

/// A command the desktop sends to this phone.
class RemoteCommand {
  const RemoteCommand({
    required this.id,
    required this.action,
    this.positionMs,
    this.deltaMs,
    this.delta,
    this.speed,
    this.docId,
    this.sentenceId,
    this.offsetS,
    this.autoplay = false,
  });

  final String? id;
  final CommandAction action;
  final int? positionMs;
  final int? deltaMs;
  final int? delta;
  final double? speed;
  final String? docId;
  final String? sentenceId;
  final double? offsetS;
  final bool autoplay;

  /// Null for anything that is not a known, well-formed command.
  static RemoteCommand? fromJson(Object? j) {
    if (j is! Map) return null;
    final name = j['action'];
    CommandAction? a;
    for (final v in CommandAction.values) {
      if (v.name == name) a = v;
    }
    if (a == null) return null;
    return RemoteCommand(
      id: j['id']?.toString(),
      action: a,
      positionMs: (j['position_ms'] as num?)?.round(),
      deltaMs: (j['delta_ms'] as num?)?.round(),
      delta: (j['delta'] as num?)?.round(),
      speed: (j['speed'] as num?)?.toDouble(),
      docId: j['doc_id'] as String?,
      sentenceId: j['sentence_id'] as String?,
      offsetS: (j['offset_s'] as num?)?.toDouble(),
      autoplay: j['autoplay'] == true,
    );
  }
}
