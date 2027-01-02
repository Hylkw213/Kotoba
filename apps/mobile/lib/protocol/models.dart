// Wire models (docs/phone-companion-plan.md). Pure Dart.

import 'visible_text.dart';

class Credentials {
  const Credentials(this.deviceId, this.secret);
  final String deviceId;
  final String secret;
  String get bearer => '$deviceId.$secret';
}

class PairResult {
  const PairResult({
    required this.deviceId,
    required this.deviceSecret,
    required this.desktopId,
    required this.desktopName,
    this.appVersion = '',
  });
  final String deviceId;
  final String deviceSecret;
  final String desktopId;
  final String desktopName;

  /// The desktop's version of Kotoba; '' when it doesn't say (0.2.0 or older).
  final String appVersion;

  factory PairResult.fromJson(Map<String, dynamic> j) => PairResult(
    deviceId: j['device_id'] as String,
    deviceSecret: j['device_secret'] as String,
    desktopId: j['desktop_id'] as String,
    desktopName: j['desktop_name'] as String,
    appVersion: j['app_version'] as String? ?? '',
  );
}

class Hello {
  const Hello(
    this.desktopId,
    this.desktopName,
    this.apiVersion, [
    this.appVersion = '',
  ]);
  final String desktopId;
  final String desktopName;
  final int apiVersion;

  /// As [PairResult.appVersion].
  final String appVersion;

  factory Hello.fromJson(Map<String, dynamic> j) => Hello(
    j['desktop_id'] as String,
    j['desktop_name'] as String? ?? '',
    (j['api_version'] as num?)?.toInt() ?? 1,
    j['app_version'] as String? ?? '',
  );
}

/// The engine id of a book read by a person: an audiobook added on the
/// computer. No voice model makes its parts, and only that book has the voice.
const recordingEngine = 'recording';

class DocSummary {
  const DocSummary({
    required this.id,
    required this.title,
    required this.filename,
    required this.format,
    required this.status,
    required this.hasCover,
    this.error,
    this.createdAt,
    this.positionSentenceId,
    this.positionOffsetS = 0,
    this.startSentenceId,
    this.startChapterId,
    this.lastActiveAt,
    this.readingProgress,
    this.finished = false,
    this.engineId,
    this.voiceId,
    this.author,
    this.series,
    this.seriesIndex,
    this.startedOnPhone = false,
    this.totalWords,
    this.speed = 1,
    this.language,
    this.learning = false,
    this.audioMode,
    this.preparedAt,
    this.textVersion,
    this.skips = '',
    this.recordingVoiceId,
    this.textGrowing = false,
  });
  final String id;
  final String title;
  final String filename;
  final String format;
  final String status;
  final bool hasCover;
  final String? error;
  final String? createdAt;
  final String? positionSentenceId;
  final double positionOffsetS;

  /// Where the real content starts (after cover / copyright / contents ...)
  /// when the desktop's "start at the first chapter" setting is on; null
  /// when it is off, there is nothing to skip, or on an older desktop.
  final String? startSentenceId;
  final String? startChapterId;
  final String? lastActiveAt;

  /// Where a listener with no local position begins: the desktop reading
  /// position, else the start of the real content (offset 0).
  String? get resumeSentenceId => positionSentenceId ?? startSentenceId;
  double get resumeOffsetS => positionSentenceId != null ? positionOffsetS : 0;

  /// 0-1 fraction of the text the desktop reading position is at; null until
  /// a position has been written.
  final double? readingProgress;

  /// The desktop's explicit "mark as finished" toggle.
  final bool finished;

  /// The engine / voice the desktop synthesizes this book with (what the
  /// streaming audio routes take as `e` / `v`); null on old desktops.
  final String? engineId;
  final String? voiceId;

  /// Author / series as the desktop has them (its manual edits win over what
  /// the file said); null when unknown or on an older desktop.
  final String? author;
  final String? series;
  final double? seriesIndex;

  /// Listened to on this phone (a saved position), whatever the desktop
  /// last said. Set by the Library from the phone's own positions, never
  /// sent or stored: offline it is the only listening history there is.
  final bool startedOnPhone;

  /// The book's word count (null until counted, or on an older desktop),
  /// its playback speed and its language tag ("en", "nl-NL"): the Prepare
  /// sheet's "about how long" comes from them.
  final int? totalWords;
  final double speed;
  final String? language;

  /// Language learning is on for this book (turned on on the computer).
  final bool learning;

  /// `stream`, `save` or `full` (the whole book was asked for: Prepare);
  /// null on an older desktop.
  final String? audioMode;

  /// When the computer finished preparing the whole book; null when it never
  /// has, or its audio was removed since.
  final String? preparedAt;

  /// Changes when the computer extracts the book's text again; null on an
  /// older desktop. Tells a saved copy of the text apart from a newer one.
  final int? textVersion;

  /// What the book is set to skip when read aloud (the names of the
  /// computer's `skip_*` settings that are on): tells a saved copy of its
  /// parts apart from one made before a change.
  /// Read by a person, a book skips what they left out, and nothing else.
  final String skips;

  /// The voice of the audiobook added to this book on the computer, also while
  /// another voice is chosen; null without one (or on an older desktop).
  final String? recordingVoiceId;

  /// The computer is still writing the book down from its audiobook: it gets
  /// longer.
  final bool textGrowing;

  /// This book as listened to on this phone: marked [startedOnPhone], and
  /// with [progress] (how far, 0-1, from the phone's own position and
  /// timeline) in place of the desktop's when given.
  DocSummary withPhoneListening({double? progress}) => DocSummary(
    id: id,
    title: title,
    filename: filename,
    format: format,
    status: status,
    hasCover: hasCover,
    error: error,
    createdAt: createdAt,
    positionSentenceId: positionSentenceId,
    positionOffsetS: positionOffsetS,
    startSentenceId: startSentenceId,
    startChapterId: startChapterId,
    lastActiveAt: lastActiveAt,
    readingProgress: progress ?? readingProgress,
    finished: finished,
    engineId: engineId,
    voiceId: voiceId,
    author: author,
    series: series,
    seriesIndex: seriesIndex,
    startedOnPhone: true,
    totalWords: totalWords,
    speed: speed,
    language: language,
    learning: learning,
    audioMode: audioMode,
    preparedAt: preparedAt,
    textVersion: textVersion,
    skips: skips,
    recordingVoiceId: recordingVoiceId,
    textGrowing: textGrowing,
  );

  bool get isReady => status == 'ready';

  factory DocSummary.fromJson(Map<String, dynamic> j) => DocSummary(
    id: j['id'] as String,
    title: bookTitle(j['title'] as String?, j['filename'] as String?),
    filename: (j['filename'] as String?) ?? '',
    format: (j['format'] as String?) ?? 'pdf',
    status: (j['status'] as String?) ?? 'unknown',
    hasCover: (j['has_cover'] as bool?) ?? false,
    error: j['error'] as String?,
    createdAt: j['created_at'] as String?,
    positionSentenceId: j['position_sentence_id'] as String?,
    positionOffsetS: (j['position_offset_s'] as num?)?.toDouble() ?? 0,
    startSentenceId: j['start_sentence_id'] as String?,
    startChapterId: j['start_chapter_id'] as String?,
    lastActiveAt: j['last_active_at'] as String?,
    readingProgress: (j['reading_progress'] as num?)?.toDouble(),
    finished: (j['finished'] as bool?) ?? false,
    engineId: j['engine_id'] as String?,
    voiceId: j['voice_id'] as String?,
    author: j['author'] as String?,
    series: j['series'] as String?,
    seriesIndex: (j['series_index'] as num?)?.toDouble(),
    totalWords: (j['total_words'] as num?)?.toInt(),
    speed: (j['speed'] as num?)?.toDouble() ?? 1,
    language: j['language'] as String?,
    learning: (j['learning'] as bool?) ?? false,
    audioMode: j['audio_mode'] as String?,
    preparedAt: j['prepared_at'] as String?,
    textVersion: (j['text_version'] as num?)?.toInt(),
    skips:
        j['skips'] as String? ??
        (j['engine_id'] == recordingEngine
            ? recordingEngine
            : ([
                for (final k in j.keys)
                  if (k.startsWith('skip_') && j[k] == true) k,
              ]..sort()).join(',')),
    recordingVoiceId: j['recording_voice_id'] as String?,
    textGrowing: j['text_growing'] == true,
  );

  /// The api's field names, so [DocSummary.fromJson] reads it back (the
  /// Library's offline copy).
  Map<String, dynamic> toJson() => {
    'id': id,
    'title': title,
    'filename': filename,
    'format': format,
    'status': status,
    'has_cover': hasCover,
    'error': ?error,
    'created_at': ?createdAt,
    'position_sentence_id': ?positionSentenceId,
    'position_offset_s': positionOffsetS,
    'start_sentence_id': ?startSentenceId,
    'start_chapter_id': ?startChapterId,
    'last_active_at': ?lastActiveAt,
    'reading_progress': ?readingProgress,
    'finished': finished,
    'engine_id': ?engineId,
    'voice_id': ?voiceId,
    'author': ?author,
    'series': ?series,
    'series_index': ?seriesIndex,
    'total_words': ?totalWords,
    'speed': speed,
    'language': ?language,
    'learning': learning,
    'audio_mode': ?audioMode,
    'prepared_at': ?preparedAt,
    'text_version': ?textVersion,
    if (skips.isNotEmpty) 'skips': skips,
    'recording_voice_id': ?recordingVoiceId,
    if (textGrowing) 'text_growing': true,
  };
}

/// A voice model on the computer (`GET /api/models`), as the Prepare sheet
/// needs it. The phone only reads them: downloading one happens on the
/// computer. "ready" also covers a downloaded model whose engine is stopped
/// (it starts when the book is prepared).
class VoiceModel {
  const VoiceModel({
    required this.id,
    required this.displayName,
    required this.state,
    this.speedX,
    this.languages = const [],
  });
  final String id;
  final String displayName;

  /// off (not downloaded) / starting / downloading / loading / ready /
  /// error / unavailable.
  final String state;

  /// Times faster than real time it makes audio on that computer (measured
  /// there once it has made some, a first guess before that).
  final double? speedX;
  final List<String> languages;

  bool get isReady => state == 'ready';

  /// This computer can't run it at all (no graphics card, ...).
  bool get isUnavailable => state == 'unavailable';

  factory VoiceModel.fromJson(Map<String, dynamic> j) => VoiceModel(
    id: j['id'] as String,
    displayName: (j['display_name'] as String?) ?? j['id'] as String,
    state: (j['state'] as String?) ?? 'off',
    speedX: (j['speed_x'] as num?)?.toDouble(),
    languages: [
      for (final l in (j['languages'] as List?) ?? const [])
        if (l is String) l,
    ],
  );

  Map<String, dynamic> toJson() => {
    'id': id,
    'display_name': displayName,
    'state': state,
    'speed_x': ?speedX,
    'languages': languages,
  };
}

/// One voice of a running engine (`GET /api/engines`).
class EngineVoice {
  const EngineVoice({
    required this.id,
    required this.name,
    this.description,
    this.language = 'en-US',
    this.languageLabel,
    this.made,
  });
  final String id;
  final String name;
  final String? description;
  final String language;
  final String? languageLabel;

  /// How the user made it ("blend", "design", "clone", "pace"); null for a
  /// voice that came with the model.
  final String? made;

  /// One the user made on the computer, not one of the model's own.
  bool get isOwn => made != null;

  factory EngineVoice.fromJson(Map<String, dynamic> j) => EngineVoice(
    id: j['id'] as String,
    name: (j['name'] as String?) ?? j['id'] as String,
    description: j['description'] as String?,
    language: (j['language'] as String?) ?? 'en-US',
    languageLabel: j['language_label'] as String?,
    made: j['made'] as String?,
  );

  Map<String, dynamic> toJson() => {
    'id': id,
    'name': name,
    'description': ?description,
    'language': language,
    'language_label': ?languageLabel,
    'made': ?made,
  };
}

/// A voice engine as `GET /api/engines` lists it: its voices (empty while
/// it isn't running) and the one it starts on.
class EngineInfo {
  const EngineInfo({
    required this.id,
    this.defaultVoice,
    this.voices = const [],
  });
  final String id;
  final String? defaultVoice;
  final List<EngineVoice> voices;

  factory EngineInfo.fromJson(Map<String, dynamic> j) => EngineInfo(
    id: j['id'] as String,
    defaultVoice: j['default_voice'] as String?,
    voices: [
      for (final v in (j['voices'] as List?) ?? const [])
        // A voice the user mixed but hasn't installed can't read a book.
        if (v is Map<String, dynamic> &&
            !(v['blend'] != null && v['installed'] == false))
          EngineVoice.fromJson(v),
    ],
  );
}

/// A collection of books: one of the phone's own (`PhoneCollections`), or
/// one of the computer's as an import reads it.
class PhoneCollection {
  const PhoneCollection({
    required this.id,
    required this.name,
    this.bookIds = const {},
  });
  final String id;
  final String name;

  /// The books in it ([DocSummary.id]), in the order they were added.
  final Set<String> bookIds;

  PhoneCollection copyWith({String? name, Set<String>? bookIds}) =>
      PhoneCollection(
        id: id,
        name: name ?? this.name,
        bookIds: bookIds ?? this.bookIds,
      );

  /// The api's field names, also in the phone's own file.
  factory PhoneCollection.fromJson(Map<String, dynamic> j) => PhoneCollection(
    id: j['id'] as String,
    name: j['name'] as String,
    bookIds: {
      for (final d in (j['document_ids'] as List?) ?? const []) d as String,
    },
  );

  Map<String, dynamic> toJson() => {
    'id': id,
    'name': name,
    'document_ids': [...bookIds],
  };
}

/// One entry of `GET /api/docs/{id}/chunks` -- what streaming playback needs.
class StreamChunk {
  const StreamChunk({
    required this.id,
    required this.index,
    required this.sentenceIds,
    required this.textLength,
    this.chapterId,
    this.skipped = false,
    this.textHash,
  });
  final String id;
  final int index;
  final List<String> sentenceIds;

  /// What the part's audio is made from (the start of the desktop's hash);
  /// null in a chunk list saved by an older app. Ids are only places in the
  /// book (`chunk-00012`): when its text is read again, the same id can be
  /// another part.
  final String? textHash;

  /// Whether audio made for this part is right for [other] too.
  bool sameAudio(StreamChunk other) =>
      id == other.id &&
      textLength == other.textLength &&
      (textHash == null ||
          other.textHash == null ||
          textHash == other.textHash);

  /// Skipped per the desktop's rule (front matter etc. per the book's
  /// settings): neither played nor counted in the timeline.
  final bool skipped;

  /// The chapter this chunk belongs to (titles come from `/api/docs/{id}/text`).
  final String? chapterId;

  /// Characters of text; used to estimate the duration of unsynthesized chunks.
  final int textLength;

  String get firstSentenceId => sentenceIds.isEmpty ? '' : sentenceIds.first;

  factory StreamChunk.fromJson(Map<String, dynamic> j) => StreamChunk(
    id: j['id'] as String,
    index: (j['index'] as num?)?.toInt() ?? 0,
    sentenceIds: [
      for (final id in (j['sentence_ids'] as List? ?? const []))
        if (id is String) id,
    ],
    textLength: ((j['text'] as String?) ?? '').length,
    chapterId: j['chapter_id'] as String?,
    skipped: j['skipped'] == true,
    textHash: shortHash(j['text_hash']),
  );

  /// Enough to tell parts apart; a long book has thousands in memory.
  static String? shortHash(Object? h) => h is! String || h.isEmpty
      ? null
      : h.length > 16
      ? h.substring(0, 16)
      : h;
}

/// `GET /api/docs/{id}/synthesis`: how much of the book is synthesized.
class SynthesisProgress {
  const SynthesisProgress({
    required this.total,
    required this.ready,
    this.failed = 0,
    this.pending = 0,
    this.synthesizing = 0,
  });
  final int total;
  final int ready;

  /// Chunks the desktop gave up on / has not started / is working on.
  final int failed;
  final int pending;
  final int synthesizing;
  double get fraction => total == 0 ? 0 : (ready / total).clamp(0.0, 1.0);

  factory SynthesisProgress.fromJson(Map<String, dynamic> j) =>
      SynthesisProgress(
        total: (j['total'] as num?)?.toInt() ?? 0,
        ready:
            ((j['ready'] as num?)?.toInt() ?? 0) +
            ((j['degraded'] as num?)?.toInt() ?? 0),
        failed: (j['failed'] as num?)?.toInt() ?? 0,
        pending: (j['pending'] as num?)?.toInt() ?? 0,
        synthesizing: (j['synthesizing'] as num?)?.toInt() ?? 0,
      );
}

/// Converts the api's job progress (0-100 percent; a running export at 1.4%
/// reports `1.4`, a finished one `100.0`) to a 0-1 fraction, clamped. This is
/// the ONE place the scale is handled: everything outside the protocol layer
/// uses the `fraction` getters and never sees the raw number.
double progressToFraction(num? percent) {
  final v = percent?.toDouble() ?? 0;
  if (v.isNaN) return 0;
  return (v / 100).clamp(0.0, 1.0).toDouble();
}

/// "42%" for a 0-1 fraction. Cut off, not rounded: 100% is only said of what
/// is done. (The bit extra: 0.29 * 100 is 28.999...)
String percentLabel(double fraction) =>
    '${(fraction.clamp(0.0, 1.0) * 100 + 1e-6).floor()}%';

double? _countFraction(RegExpMatch m) {
  final a = int.tryParse(m.group(1)!), b = int.tryParse(m.group(2)!);
  return a == null || b == null || b == 0 ? null : a / b;
}

/// How far an export is (0-1): the job's own "120/541" count is the truer
/// figure while it makes the audio.
double exportFraction({
  String? stage,
  String? message,
  required double fraction,
}) {
  if (stage != 'synthesizing') return fraction;
  final counts = RegExp(r'(\d+)\s*/\s*(\d+)').firstMatch(message ?? '');
  return counts == null ? fraction : _countFraction(counts) ?? fraction;
}

/// Human text for an export's state, e.g. "Generating audio (42%)".
String exportProgressText({
  String? stage,
  String? message,
  required double fraction,
}) {
  String base;
  switch (stage) {
    case 'synthesizing':
      base = 'Generating audio';
    case 'decoding':
    case 'encoding':
      base = 'Putting the file together';
    case 'pending':
      base = 'Waiting to start';
    default:
      base = (message != null && message.isNotEmpty)
          ? message
          : (stage == null || stage.isEmpty
                ? 'Working'
                : '${stage[0].toUpperCase()}${stage.substring(1)}');
  }
  final done = exportFraction(
    stage: stage,
    message: message,
    fraction: fraction,
  );
  return '$base (${percentLabel(done)})';
}

class ExportItem {
  const ExportItem({
    required this.jobId,
    required this.status,
    required this.progress,
    this.message,
    this.format,
    this.sizeBytes,
    this.filename,
    this.createdAt,
    this.finishedAt,
    this.stage,
    this.deliveredAt,
    this.filePresent = true,
    this.chapterIds,
    this.chapters,
    this.outdated = false,
  });
  final String jobId;

  /// pending | running | done | failed | missing | cancelled
  final String status;

  /// Raw api value, 0-100 percent. Use [fraction].
  final double progress;

  /// Current export stage from `progress_snapshot` (synthesizing/decoding/...).
  final String? stage;
  final String? message;
  final String? format;
  final int? sizeBytes;
  final String? filename;
  final String? createdAt;
  final String? finishedAt;

  /// ISO time the phone confirmed delivery; null until then.
  final String? deliveredAt;

  /// False once the desktop removed its copy (older desktops omit it: true).
  final bool filePresent;

  /// The selected chapters and their name ("Chapters 3-4"); null: the whole
  /// book.
  final List<String>? chapterIds;
  final String? chapters;

  /// The book reads something else by now (its text, title, language, voice,
  /// or what is skipped). Older desktops don't say.
  final bool outdated;

  /// Progress as a 0-1 fraction (the api sends 0-100).
  double get fraction => progressToFraction(progress);

  bool get isDone => status == 'done';

  /// A phone confirmed delivery (status stays `done`).
  bool get isDelivered => deliveredAt != null;

  /// The desktop no longer has the file (`download_url` is null).
  bool get removedFromComputer => !filePresent;
  bool get isActive => status == 'pending' || status == 'running';

  factory ExportItem.fromJson(Map<String, dynamic> j) => ExportItem(
    jobId: j['job_id'] as String,
    status: j['status'] as String,
    progress: (j['progress'] as num?)?.toDouble() ?? 0,
    message: j['message'] as String?,
    format: j['format'] as String?,
    sizeBytes: (j['size_bytes'] as num?)?.toInt(),
    filename: j['filename'] as String?,
    createdAt: j['created_at'] as String?,
    finishedAt: j['finished_at'] as String?,
    deliveredAt: j['delivered_at'] as String?,
    filePresent: j['file_present'] as bool? ?? true,
    chapterIds: (j['chapter_ids'] as List?)?.cast<String>(),
    chapters: j['chapters_label'] as String?,
    outdated: j['outdated'] as bool? ?? false,
    stage: (j['progress_snapshot'] is Map)
        ? (j['progress_snapshot'] as Map)['stage'] as String?
        : null,
  );
}

class JobInfo {
  const JobInfo({
    required this.id,
    required this.docId,
    required this.status,
    required this.progress,
    this.message,
  });
  final String id;
  final String docId;
  final String status;

  /// Raw api value, 0-100 percent. Use [fraction].
  final double progress;
  final String? message;

  /// Progress as a 0-1 fraction (the api sends 0-100).
  double get fraction => progressToFraction(progress);

  bool get isFinished =>
      status == 'done' || status == 'failed' || status == 'cancelled';

  factory JobInfo.fromJson(Map<String, dynamic> j) => JobInfo(
    id: j['id'] as String,
    docId: (j['doc_id'] as String?) ?? '',
    status: j['status'] as String,
    progress: (j['progress'] as num?)?.toDouble() ?? 0,
    message: j['message'] as String?,
  );
}

/// One row of `GET /phone/v1/exports/running` (exports this phone started
/// that the desktop is still watching). `progress` is 0-100.
class RunningExport {
  const RunningExport({
    required this.jobId,
    required this.docId,
    this.title,
    this.format,
    required this.status,
    required this.progress,
    this.stage,
    this.message,
    this.chapters,
  });
  final String jobId;
  final String docId;

  /// "Chapters 3-4"; null: the whole book.
  final String? chapters;

  /// Null until the desktop's first poll: fall back to the tracked row.
  final String? title;
  final String? format;
  final String status;
  final double progress;
  final String? stage;
  final String? message;

  factory RunningExport.fromJson(Map<String, dynamic> j) => RunningExport(
    jobId: j['job_id'].toString(),
    docId: (j['doc_id'] ?? '').toString(),
    title: j['title']?.toString(),
    format: j['format']?.toString(),
    status: (j['status'] ?? 'running').toString(),
    progress: (j['progress'] as num?)?.toDouble() ?? 0,
    stage: j['stage'] as String?,
    message: j['message'] as String?,
    chapters: j['chapters'] as String?,
  );
}

class TimelineChapter {
  const TimelineChapter(this.title, this.startMs, this.endMs);
  final String title;
  final int startMs;
  final int endMs;
}

class TimelineSegment {
  const TimelineSegment(
    this.chunkId,
    this.sentenceId,
    this.startMs,
    this.endMs, {
    this.sentenceIds = const [],
  });
  final String chunkId;

  /// The chunk's first sentence id (what the phone pushes as its position).
  final String sentenceId;

  /// Every sentence id of the chunk, in order (empty from older desktops).
  final List<String> sentenceIds;
  final int startMs;
  final int endMs;
}

/// `GET /api/exports/{id}/timeline`.
class Timeline {
  const Timeline({
    required this.exportId,
    required this.docId,
    required this.durationMs,
    required this.chapters,
    required this.segments,
  });
  final String exportId;
  final String docId;
  final int durationMs;
  final List<TimelineChapter> chapters;
  final List<TimelineSegment> segments;

  factory Timeline.fromJson(Map<String, dynamic> j) => Timeline(
    exportId: (j['export_id'] as String?) ?? '',
    docId: (j['doc_id'] as String?) ?? '',
    durationMs: (j['duration_ms'] as num?)?.toInt() ?? 0,
    chapters: [
      for (final c in (j['chapters'] as List? ?? const []))
        TimelineChapter(
          c['title'] as String? ?? '',
          (c['start_ms'] as num).toInt(),
          (c['end_ms'] as num).toInt(),
        ),
    ],
    segments: [
      for (final s in (j['segments'] as List? ?? const []))
        TimelineSegment(
          s['chunk_id'] as String? ?? '',
          s['sentence_id'] as String? ?? '',
          (s['start_ms'] as num).toInt(),
          (s['end_ms'] as num).toInt(),
          sentenceIds: [
            for (final id in (s['sentence_ids'] as List? ?? const []))
              if (id is String) id,
          ],
        ),
    ],
  );
}

/// A part whose voice needs the desktop's graphics card, which isn't ready to
/// use yet: it is made once the desktop has restarted with it.
class WaitsForCard implements Exception {}

/// Non-2xx answer from the desktop.
class ApiException implements Exception {
  ApiException(this.status, this.body);
  final int status;
  final String body;
  bool get unauthorized => status == 401;
  bool get notFound => status == 404;
  bool get gone => status == 410;
  @override
  String toString() => 'ApiException($status): $body';
}

/// Cooperative cancel flag for long transfers.
class CancelToken {
  bool _cancelled = false;
  final List<void Function()> _listeners = [];
  bool get isCancelled => _cancelled;

  /// Marks the token cancelled and fires the registered listeners (which
  /// abort in-flight I/O immediately rather than at the next chunk).
  void cancel() {
    if (_cancelled) return;
    _cancelled = true;
    for (final l in List.of(_listeners)) {
      l();
    }
    _listeners.clear();
  }

  /// Runs [l] on cancel (now, if already cancelled). Returns a remover.
  void Function() listen(void Function() l) {
    if (_cancelled) {
      l();
      return () {};
    }
    _listeners.add(l);
    return () => _listeners.remove(l);
  }
}

class TransferCancelled implements Exception {
  @override
  String toString() => 'Transfer cancelled';
}

/// What we remember about the paired desktop.
class DesktopRecord {
  const DesktopRecord({required this.id, required this.name, required this.fp});
  final String id;
  final String name;
  final String fp;

  Map<String, dynamic> toJson() => {'id': id, 'name': name, 'fp': fp};

  factory DesktopRecord.fromJson(Map<String, dynamic> j) => DesktopRecord(
    id: j['id'] as String,
    name: j['name'] as String,
    fp: j['fp'] as String,
  );
}

/// One item of `GET /phone/v1/inbox`: an export the desktop wants to send.
class InboxItem {
  const InboxItem({
    required this.id,
    required this.exportId,
    required this.docId,
    required this.title,
    this.format,
    this.sizeBytes,
    this.chapters,
  });
  final String id;
  final String exportId;
  final String docId;
  final String title;
  final String? format;
  final int? sizeBytes;

  /// Which chapters the file has ("Chapters 3-4"); null: the whole book.
  final String? chapters;

  factory InboxItem.fromJson(Map<String, dynamic> j) => InboxItem(
    id: j['id'].toString(),
    exportId: j['export_id'].toString(),
    docId: j['doc_id'].toString(),
    title: (j['title'] ?? 'Audiobook').toString(),
    format: j['format'] as String?,
    sizeBytes: (j['size_bytes'] as num?)?.toInt(),
    chapters: j['chapters'] as String?,
  );
}

/// One book in the desktop's preparation queue (`GET /api/generation`
/// `items[]`): the computer is making its audio, or it is waiting its turn.
class DesktopQueueItem {
  const DesktopQueueItem({
    required this.docId,
    required this.title,
    required this.position,
    required this.state,
    required this.total,
    required this.ready,
    this.failed = 0,
    this.etaS,
    this.waitsForVoice = false,
  });
  final String docId;
  final String title;

  /// 0-based place in the queue.
  final int position;

  /// `generating`, `queued` or `failed`.
  final String state;
  final int total;
  final int ready;
  final int failed;

  /// Seconds until the computer has prepared it; null when unknown.
  final double? etaS;

  /// The computer's voice for it isn't running: still starting, or it stopped.
  final bool waitsForVoice;

  bool get isGenerating => state == 'generating';
  bool get isFailed => state == 'failed';
  double get fraction => total == 0 ? 0 : (ready / total).clamp(0.0, 1.0);

  factory DesktopQueueItem.fromJson(Map<String, dynamic> j) => DesktopQueueItem(
    docId: j['doc_id'] as String,
    title: (j['title'] as String?) ?? '',
    position: (j['position'] as num?)?.toInt() ?? 0,
    state: (j['state'] as String?) ?? 'queued',
    total: (j['total'] as num?)?.toInt() ?? 0,
    ready: (j['ready'] as num?)?.toInt() ?? 0,
    failed: (j['failed'] as num?)?.toInt() ?? 0,
    etaS: (j['eta_s'] as num?)?.toDouble(),
    waitsForVoice: (j['waits_for_voice'] as bool?) ?? false,
  );
}

/// The desktop's preparation queue: which books the computer is making audio
/// for, in order, and whether it is held back.
class DesktopQueue {
  const DesktopQueue({
    this.items = const [],
    this.paused = false,
    this.downloadsPaused = false,
  });
  final List<DesktopQueueItem> items;

  /// The queue is held: another app needs the graphics card. The book that is
  /// listened to can still be read, on the processor: its item is generating.
  final bool paused;

  /// "Pause all downloads" is on in the desktop's Queue.
  final bool downloadsPaused;

  bool get isGenerating => items.any((i) => i.isGenerating);

  DesktopQueueItem? itemFor(String docId) {
    for (final i in items) {
      if (i.docId == docId) return i;
    }
    return null;
  }

  factory DesktopQueue.fromJson(Map<String, dynamic> j) => DesktopQueue(
    items: [
      for (final i in (j['items'] as List?) ?? const [])
        DesktopQueueItem.fromJson(i as Map<String, dynamic>),
    ],
    paused: (j['paused'] as bool?) ?? false,
    downloadsPaused: (j['downloads_paused'] as bool?) ?? false,
  );
}
