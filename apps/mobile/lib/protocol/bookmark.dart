// A bookmark / note as the phone keeps it. Pure Dart.

/// One bookmark of a book (`GET /api/docs/{id}/bookmarks` on the desktop),
/// plus the local sync flag. Created on the phone with a client-made uuid
/// (it works offline); edits and deletes are queued with [dirty] until they
/// reach the desktop. A delete is a tombstone ([deletedAt]) so it syncs.
class PhoneBookmark {
  const PhoneBookmark({
    required this.id,
    required this.docId,
    required this.sentenceId,
    required this.createdAt,
    required this.updatedAt,
    this.endSentenceId,
    this.offsetS = 0,
    this.quote = '',
    this.chapterTitle,
    this.note,
    this.lost = false,
    this.deletedAt,
    this.syncedAt,
    this.dirty = false,
  });

  final String id;
  final String docId;
  final String sentenceId;
  final String? endSentenceId;
  final double offsetS;

  /// The sentence text. Empty for a bookmark made offline without the book's
  /// text at hand; the desktop fills it in when the bookmark syncs.
  final String quote;
  final String? chapterTitle;
  final String? note;

  /// The desktop could not find the passage again after a re-extract.
  final bool lost;

  /// ISO UTC timestamps; compared by instant, not as text.
  final String createdAt;
  final String updatedAt;
  final String? deletedAt;

  /// When the desktop stored this row, by the desktop's clock (the sync
  /// cursor). Null from an older desktop and for rows made here.
  final String? syncedAt;

  /// Not yet known to the desktop (created, edited or deleted here).
  final bool dirty;

  bool get isDeleted => deletedAt != null;
  bool get hasNote => (note ?? '').trim().isNotEmpty;
  DateTime get updated => DateTime.parse(updatedAt);

  PhoneBookmark copyWith({
    String? note,
    bool clearNote = false,
    String? updatedAt,
    String? deletedAt,
    bool clearDeleted = false,
    bool? dirty,
  }) => PhoneBookmark(
    id: id,
    docId: docId,
    sentenceId: sentenceId,
    endSentenceId: endSentenceId,
    offsetS: offsetS,
    quote: quote,
    chapterTitle: chapterTitle,
    note: clearNote ? null : (note ?? this.note),
    lost: lost,
    createdAt: createdAt,
    updatedAt: updatedAt ?? this.updatedAt,
    deletedAt: clearDeleted ? null : (deletedAt ?? this.deletedAt),
    syncedAt: syncedAt,
    dirty: dirty ?? this.dirty,
  );

  /// From the desktop's JSON (always clean: it is what the desktop has).
  factory PhoneBookmark.fromApi(Map<String, dynamic> j) => PhoneBookmark(
    id: j['id'] as String,
    docId: j['document_id'] as String,
    sentenceId: j['sentence_id'] as String,
    endSentenceId: j['end_sentence_id'] as String?,
    offsetS: (j['offset_s'] as num?)?.toDouble() ?? 0,
    quote: (j['quote'] as String?) ?? '',
    chapterTitle: j['chapter_title'] as String?,
    note: j['note'] as String?,
    lost: j['lost'] == true,
    createdAt: j['created_at'] as String,
    updatedAt: j['updated_at'] as String,
    deletedAt: j['deleted_at'] as String?,
    syncedAt: j['synced_at'] as String?,
  );

  /// The body of `POST /api/docs/{id}/bookmarks` (an upsert by [id]).
  Map<String, Object?> toApiBody() => {
    'id': id,
    'sentence_id': sentenceId,
    'end_sentence_id': ?endSentenceId,
    'offset_s': offsetS,
    if (quote.isNotEmpty) 'quote': quote,
    'chapter_title': ?chapterTitle,
    'note': note,
    'created_at': createdAt,
    'updated_at': updatedAt,
  };

  Map<String, dynamic> toJson() => {
    'id': id,
    'doc_id': docId,
    'sentence_id': sentenceId,
    'end_sentence_id': endSentenceId,
    'offset_s': offsetS,
    'quote': quote,
    'chapter_title': chapterTitle,
    'note': note,
    'lost': lost,
    'created_at': createdAt,
    'updated_at': updatedAt,
    'deleted_at': deletedAt,
    'synced_at': syncedAt,
    'dirty': dirty,
  };

  factory PhoneBookmark.fromJson(Map<String, dynamic> j) => PhoneBookmark(
    id: j['id'] as String,
    docId: j['doc_id'] as String,
    sentenceId: j['sentence_id'] as String,
    endSentenceId: j['end_sentence_id'] as String?,
    offsetS: (j['offset_s'] as num?)?.toDouble() ?? 0,
    quote: (j['quote'] as String?) ?? '',
    chapterTitle: j['chapter_title'] as String?,
    note: j['note'] as String?,
    lost: j['lost'] == true,
    createdAt: j['created_at'] as String,
    updatedAt: j['updated_at'] as String,
    deletedAt: j['deleted_at'] as String?,
    syncedAt: j['synced_at'] as String?,
    dirty: j['dirty'] == true,
  );
}
