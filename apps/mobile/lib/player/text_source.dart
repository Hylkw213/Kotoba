import 'dart:convert';
import 'dart:io';

import '../protocol/book_text.dart';
import '../protocol/book_text_loader.dart';
import '../protocol/kotoba_api.dart';
import '../protocol/models.dart';
import '../protocol/text_models.dart';
import '../storage/json_file.dart';

/// Where a downloaded export's book text is kept: next to the audio file.
String textSidecarPath(String audioPath) => '$audioPath.text.json';

/// Writes [chunks] to [path] (the offline copy of the book's text).
Future<void> writeTextSidecar(String path, List<TextChunk> chunks) async {
  final f = File(path);
  await f.parent.create(recursive: true);
  await f.writeAsString(jsonEncode([for (final c in chunks) c.toJson()]));
}

/// Reads a text sidecar; null when absent or unreadable.
Future<List<TextChunk>?> readTextSidecar(String path) async {
  try {
    final f = File(path);
    if (!await f.exists()) return null;
    return await readJsonFile(path, _chunksFromJson);
  } catch (_) {
    return null;
  }
}

List<TextChunk> _chunksFromJson(Object? j) => [
  for (final c in j as List) TextChunk.fromJson(c as Map<String, dynamic>),
];

/// Where a downloaded export's chapters + exact sentence ranges are kept.
String bookSidecarPath(String audioPath) => '$audioPath.book.json';

/// Raised when the text is neither cached nor reachable.
class TextUnavailable implements Exception {
  @override
  String toString() => 'TextUnavailable';
}

/// Where the read-along view gets its text from. Tests substitute a fake.
abstract class TextSource {
  /// The book's chunks; throws [TextUnavailable] (or any error) when neither
  /// a saved copy nor the desktop can provide them.
  Future<List<TextChunk>> loadChunks();

  /// Word timings of one chunk; null when not available (yet).
  Future<List<ChunkWord>?> loadWords(String chunkId);

  /// Exact sentence ranges + chapters; null when not available (the view
  /// then splits sentences itself).
  Future<BookText?> loadBookText();
}

/// [TextSource] over the desktop api, with an optional on-disk copy: read
/// first when present, written after a successful fetch (so a download made
/// before text was saved fills in the next time it is opened online).
class ApiTextSource implements TextSource {
  ApiTextSource({
    required this.api,
    required this.docId,
    this.cachePath,
    this.doc,
    this.words = false,
    this.book,
    this.localWords,
    this.preferApi = false,
  });

  /// With the desktop in reach, its text counts and the copy at [cachePath]
  /// only follows it (a book without saved audio that fits the copy).
  final bool preferApi;

  /// Saved word timings (a chunk-by-chunk download); read before asking the
  /// desktop, so read-along works offline.
  final Future<List<ChunkWord>?> Function(String chunkId)? localWords;

  /// Chapters and exact sentence ranges (shared with the stream backend).
  final BookTextLoader? book;

  final KotobaApi? Function() api;
  final String docId;
  final String? cachePath;

  /// Needed for [words] (engine + voice); fetched when it lacks them.
  final DocSummary? doc;

  /// Fetch word timings (streaming, where the chunk audio is the doc's own).
  final bool words;
  String? _e, _v;

  @override
  Future<List<TextChunk>> loadChunks() async {
    final path = cachePath;
    List<TextChunk>? cached;
    if (path != null) {
      cached = await readTextSidecar(path);
      // A copy from an older version lacks chapter ids and ranges: refresh
      // it when the desktop is there, else it still reads fine.
      final fresh = cached != null && cached.any((c) => c.charEnd >= 0);
      if (cached != null &&
          cached.isNotEmpty &&
          (fresh && !preferApi || api() == null)) {
        return cached;
      }
    }
    final a = api();
    if (a == null) throw TextUnavailable();
    final List<TextChunk> chunks;
    try {
      chunks = await a.getTextChunks(docId);
    } catch (_) {
      if (cached != null && cached.isNotEmpty) return cached;
      rethrow;
    }
    if (path != null && chunks.isNotEmpty) {
      try {
        await writeTextSidecar(path, chunks);
      } catch (_) {}
    }
    return chunks;
  }

  @override
  Future<BookText?> loadBookText() async => book?.load();

  @override
  Future<List<ChunkWord>?> loadWords(String chunkId) async {
    if (!words) return null;
    final saved = await localWords?.call(chunkId);
    if (saved != null) return saved;
    final a = api();
    if (a == null) return null;
    if (_e == null || _v == null) {
      var e = doc?.engineId, v = doc?.voiceId;
      if (e == null || v == null) {
        final fresh = await a.getDoc(docId);
        e = fresh.engineId;
        v = fresh.voiceId;
      }
      if (e == null || v == null) return null;
      _e = e;
      _v = v;
    }
    return a.chunkWords(docId, chunkId, _e!, _v!);
  }
}
