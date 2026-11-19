// Position-sync decisions and the pending-push record. Pure Dart.

/// A position waiting to be (or just) pushed to the desktop. Latest wins per
/// document.
class PendingPosition {
  const PendingPosition({
    required this.docId,
    required this.sentenceId,
    required this.offsetS,
    required this.atMs,
  });
  final String docId;
  final String sentenceId;
  final double offsetS;

  /// Epoch ms when it was recorded.
  final int atMs;

  Map<String, dynamic> toJson() => {
    'doc_id': docId,
    'sentence_id': sentenceId,
    'offset_s': offsetS,
    'at_ms': atMs,
  };
  factory PendingPosition.fromJson(Map<String, dynamic> j) => PendingPosition(
    docId: j['doc_id'] as String,
    sentenceId: j['sentence_id'] as String,
    offsetS: (j['offset_s'] as num).toDouble(),
    atMs: (j['at_ms'] as num).toInt(),
  );
}

/// Parses the desktop's ISO timestamp; no zone designator means UTC.
DateTime? parseDesktopTime(String? s) {
  if (s == null || s.isEmpty) return null;
  final hasZone = RegExp(r'(Z|[+-]\d\d:?\d\d)$').hasMatch(s);
  return DateTime.tryParse(hasZone ? s : '${s}Z');
}

/// Offer "continue from desktop position" only if the desktop was active more
/// recently than our last local position update AND its position differs from
/// ours by more than [thresholdMs].
bool shouldOfferDesktopResume({
  required DateTime? desktopActiveAt,
  required DateTime? localUpdatedAt,
  required int? desktopMs,
  required int localMs,
  int thresholdMs = 30000,
}) {
  if (desktopActiveAt == null || desktopMs == null) return false;
  if (localUpdatedAt != null && !desktopActiveAt.isAfter(localUpdatedAt)) {
    return false;
  }
  return (desktopMs - localMs).abs() > thresholdMs;
}

/// "Newer wins" for a position recorded locally (maybe while offline) at
/// [localAtMs]: push it only if the desktop has not been active since.
/// Otherwise the desktop's position is newer and the local one is dropped.
bool shouldPushPending({
  required int localAtMs,
  required DateTime? desktopActiveAt,
}) {
  if (desktopActiveAt == null) return true;
  return localAtMs > desktopActiveAt.millisecondsSinceEpoch;
}
