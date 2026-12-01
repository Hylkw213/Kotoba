import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'book_text.dart';
import 'bundle.dart';
import 'kotoba_api.dart';
import 'models.dart';
import 'text_models.dart';

/// What the progressive (chunk-by-chunk) download needs from the desktop.
/// Tests substitute a fake; [KotobaDownloadApi] is the real one.
abstract class DownloadApi {
  Future<DocSummary> getDoc(String docId);
  Future<List<StreamChunk>> getChunks(String docId);

  /// Seconds per chunk (indexed like [getChunks]); null = not synthesized.
  Future<List<double?>> getDurations(String docId, String e, String v);
  Future<SynthesisProgress> synthesisProgress(String docId, String e, String v);

  /// Asks the desktop to synthesize the whole book in the background.
  /// True when this call put the book in the computer's queue, false when
  /// it was queued already (or is finished), null when the desktop does not
  /// say (older desktops). Only a book the phone queued itself is taken out
  /// of the queue again when its download is deleted.
  Future<bool?> synthesizeAll(String docId);

  /// [background]: current desktops ignore it (the book is already queued
  /// by [synthesizeAll]); older ones in "balanced" GPU mode served it after
  /// any listener's own requests.
  Future<void> prioritize(
    String docId,
    List<String> chunkIds, {
    bool background = false,
  });

  /// Opus bytes, or null while not synthesized (404).
  Future<Uint8List?> chunkAudio(
    String docId,
    String chunkId,
    String e,
    String v,
  );
  Future<List<ChunkWord>?> chunkWords(
    String docId,
    String chunkId,
    String e,
    String v,
  );

  /// Many parts in one request, each handed to [onPart] as it arrives.
  /// False when the desktop has no such route (fetch part by part).
  Future<bool> chunkBundle(
    String docId,
    List<String> chunkIds,
    String e,
    String v,
    void Function(BundlePart part) onPart, {
    bool Function()? cancelled,
  });
  Future<List<TextChunk>> getTextChunks(String docId);
  Future<BookText> getBookText(String docId);
  Future<Uint8List?> cover(String docId);

  /// One of the book's pictures; null when the desktop has none by that name.
  Future<Uint8List?> docImage(String docId, String name);
}

/// [DownloadApi] over [KotobaApi]. `POST .../synthesis/all` has no helper in
/// [KotobaApi], so it goes through a small client of its own on the same
/// reverse pool (same credentials); a desktop without that route (404)
/// gets the whole book as one `synthesis/priority` list instead.
class KotobaDownloadApi implements DownloadApi {
  KotobaDownloadApi(this.api);
  final KotobaApi api;

  @override
  Future<DocSummary> getDoc(String docId) => api.getDoc(docId);
  @override
  Future<List<StreamChunk>> getChunks(String docId) => api.getChunks(docId);
  @override
  Future<List<double?>> getDurations(String docId, String e, String v) =>
      api.getDurations(docId, e, v);
  @override
  Future<SynthesisProgress> synthesisProgress(
    String docId,
    String e,
    String v,
  ) => api.synthesisProgress(docId, engineId: e, voiceId: v);
  @override
  Future<void> prioritize(
    String docId,
    List<String> chunkIds, {
    bool background = false,
  }) => api.prioritizeChunks(docId, chunkIds, background: background);
  @override
  Future<Uint8List?> chunkAudio(
    String docId,
    String chunkId,
    String e,
    String v,
  ) => api.chunkAudio(docId, chunkId, e, v);
  @override
  Future<List<ChunkWord>?> chunkWords(
    String docId,
    String chunkId,
    String e,
    String v,
  ) => api.chunkWords(docId, chunkId, e, v);
  @override
  Future<bool> chunkBundle(
    String docId,
    List<String> chunkIds,
    String e,
    String v,
    void Function(BundlePart part) onPart, {
    bool Function()? cancelled,
  }) => api.chunkBundle(docId, chunkIds, e, v, onPart, cancelled: cancelled);
  @override
  Future<List<TextChunk>> getTextChunks(String docId) =>
      api.getTextChunks(docId);
  @override
  Future<BookText> getBookText(String docId) => api.getBookText(docId);
  @override
  Future<Uint8List?> cover(String docId) => api.cover(docId);
  @override
  Future<Uint8List?> docImage(String docId, String name) =>
      api.docImage(docId, name);

  @override
  Future<bool?> synthesizeAll(String docId) async {
    final pool = api.pool;
    final cred = api.credentials;
    if (pool == null || cred == null) {
      throw StateError('not connected');
    }
    final client = pool.createHttpClient();
    final int status;
    final String body;
    try {
      final req = await client
          .openUrl(
            'POST',
            Uri.parse('http://kotoba-desktop/api/docs/$docId/synthesis/all'),
          )
          .timeout(const Duration(seconds: 20));
      req.headers.set(HttpHeaders.authorizationHeader, 'Bearer ${cred.bearer}');
      req.contentLength = 0;
      final res = await req.close().timeout(const Duration(seconds: 20));
      status = res.statusCode;
      body = await res
          .transform(utf8.decoder)
          .join()
          .timeout(const Duration(seconds: 20));
    } finally {
      client.close(force: true);
    }
    if (status == 404) {
      // Older desktop: ask for every chunk, in order, instead.
      final all = await api.getChunks(docId);
      await api.prioritizeChunks(docId, [
        for (final c in all)
          if (!c.skipped) c.id,
      ]);
      return null;
    }
    if (status >= 300) throw ApiException(status, body);
    try {
      final j = jsonDecode(body);
      if (j is Map && j['added'] is bool) return j['added'] as bool;
    } catch (_) {}
    return null;
  }
}
