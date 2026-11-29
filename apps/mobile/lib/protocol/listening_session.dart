// A listening session as the phone records it. Pure Dart.

/// One stretch of listening to one book (`POST /api/stats/sessions` on the
/// desktop). Made on the phone with a client uuid, so recording works offline
/// and a resync upserts instead of double counting. [dirty] = the desktop
/// has not seen the latest version of it yet.
class PhoneSession {
  const PhoneSession({
    required this.id,
    required this.docId,
    required this.device,
    required this.startedAt,
    required this.endedAt,
    required this.listenedS,
    required this.contentS,
    this.startSentenceId,
    this.endSentenceId,
    this.reachedEnd = false,
    this.dirty = true,
  });

  final String id;
  final String docId;

  /// 'phone:' plus the pairing's device id.
  final String device;

  /// ISO UTC.
  final String startedAt;
  final String endedAt;

  /// Wall-clock playing time, and the book time it covered (speed applied).
  final double listenedS;
  final double contentS;
  final String? startSentenceId;
  final String? endSentenceId;
  final bool reachedEnd;
  final bool dirty;

  DateTime get started => DateTime.parse(startedAt);

  PhoneSession copyWith({bool? dirty}) => PhoneSession(
    id: id,
    docId: docId,
    device: device,
    startedAt: startedAt,
    endedAt: endedAt,
    listenedS: listenedS,
    contentS: contentS,
    startSentenceId: startSentenceId,
    endSentenceId: endSentenceId,
    reachedEnd: reachedEnd,
    dirty: dirty ?? this.dirty,
  );

  /// The body of `POST /api/stats/sessions`.
  Map<String, Object?> toApiBody() => {
    'id': id,
    'document_id': docId,
    'device': device,
    'started_at': startedAt,
    'ended_at': endedAt,
    'listened_s': listenedS,
    'content_s': contentS,
    'start_sentence_id': startSentenceId,
    'end_sentence_id': endSentenceId,
    'reached_end': reachedEnd,
  };

  Map<String, dynamic> toJson() => {...toApiBody(), 'dirty': dirty};

  factory PhoneSession.fromJson(Map<String, dynamic> j) => PhoneSession(
    id: j['id'] as String,
    docId: j['document_id'] as String,
    device: j['device'] as String,
    startedAt: j['started_at'] as String,
    endedAt: j['ended_at'] as String,
    listenedS: (j['listened_s'] as num).toDouble(),
    contentS: (j['content_s'] as num?)?.toDouble() ?? 0,
    startSentenceId: j['start_sentence_id'] as String?,
    endSentenceId: j['end_sentence_id'] as String?,
    reachedEnd: j['reached_end'] == true,
    dirty: j['dirty'] != false,
  );
}
