/// A finished download on the phone. This is the seam D2 (the audio player)
/// builds on: a local audio file plus the optional timeline sidecar.
class Download {
  const Download({
    required this.exportId,
    required this.docId,
    required this.docTitle,
    required this.format,
    required this.filename,
    required this.path,
    required this.sizeBytes,
    required this.downloadedAt,
    this.timelinePath,
    this.chapters,
  });

  /// The export job id (what `/api/exports/{id}/...` takes).
  final String exportId;
  final String docId;
  final String docTitle;

  /// `m4b` or `mp3`.
  final String format;
  final String filename;

  /// Absolute path of the audio file.
  final String path;

  /// Absolute path of `<file>.timeline.json` (the `GET .../timeline` body),
  /// null when the desktop had none (404).
  final String? timelinePath;
  final int sizeBytes;
  final DateTime downloadedAt;

  /// Which chapters the file has ("Chapters 3-4"); null: the whole book.
  final String? chapters;

  /// False for a file with only some of the book's chapters: it never stands
  /// in for the book itself.
  bool get isWhole => chapters == null;

  Map<String, dynamic> toJson() => {
    'export_id': exportId,
    'doc_id': docId,
    'doc_title': docTitle,
    'format': format,
    'filename': filename,
    'path': path,
    'timeline_path': timelinePath,
    'size_bytes': sizeBytes,
    'downloaded_at': downloadedAt.toIso8601String(),
    'chapters': ?chapters,
  };

  factory Download.fromJson(Map<String, dynamic> j) => Download(
    exportId: j['export_id'] as String,
    docId: j['doc_id'] as String,
    docTitle: j['doc_title'] as String,
    format: j['format'] as String,
    filename: j['filename'] as String,
    path: j['path'] as String,
    timelinePath: j['timeline_path'] as String?,
    sizeBytes: (j['size_bytes'] as num).toInt(),
    downloadedAt: DateTime.parse(j['downloaded_at'] as String),
    chapters: j['chapters'] as String?,
  );
}
