import 'dart:convert';
import 'dart:io';

import 'book_text.dart';
import 'download_api.dart';
import 'text_models.dart';
import '../storage/json_file.dart';

/// Loads a book's [BookText] once (the desktop's text.json is large): from
/// the on-disk copy when there is one, else from the desktop (and saved for
/// offline when [cachePath] is given). Shared by the text view and the stream
/// chapters. A failed load is not remembered, so it is retried next time.
///
/// With the desktop in reach, a copy of an older extraction is fetched again
/// ([BookText.version]).
class BookTextLoader {
  BookTextLoader({
    required this.api,
    required this.docId,
    this.cachePath,
    this.savedChunks,
    this.version,
  });
  final DownloadApi? Function() api;
  final String docId;
  final String? cachePath;

  /// The saved text the view shows with this copy, if any. A newer copy only
  /// takes the place of the saved one when this text is still the same in
  /// it: it belongs to the saved audio, and the offsets have to fit it.
  final Future<List<TextChunk>?> Function()? savedChunks;

  /// The desktop's current version of the text, when the caller knows it;
  /// else it is asked for.
  final int? version;
  Future<BookText?>? _f;

  Future<BookText?> load() {
    final f = _f ??= _load().then((b) {
      if (b == null) _f = null;
      return b;
    });
    return f;
  }

  Future<BookText?> _load() async {
    BookText? old;
    final path = cachePath;
    if (path != null) {
      try {
        final f = File(path);
        if (await f.exists()) {
          final b = await readJsonFile(path, _bookTextFromJson);
          if (!b.isEmpty) old = b;
        }
      } catch (_) {}
    }
    final a = api();
    if (a == null) return old;
    // Only a saved copy has a version to keep.
    final now = path == null ? null : version ?? await _currentVersion(a);
    if (old != null &&
        old.hasImageInfo &&
        (now == null || now == old.version)) {
      return old;
    }
    try {
      var b = await a.getBookText(docId);
      if (b.isEmpty) return old;
      if (old != null && !await _fitsSavedText(a)) b = old;
      b = b.withVersion(now);
      if (path != null) {
        try {
          final f = File(path);
          await f.parent.create(recursive: true);
          await f.writeAsString(jsonEncode(b.toJson()));
        } catch (_) {}
      }
      return b;
    } catch (_) {
      return old;
    }
  }

  Future<int?> _currentVersion(DownloadApi a) async {
    try {
      final d = await a.getDoc(docId).timeout(const Duration(seconds: 4));
      return d.textVersion;
    } catch (_) {
      return null;
    }
  }

  Future<bool> _fitsSavedText(DownloadApi a) async {
    final saved = await savedChunks?.call();
    if (saved == null) return true;
    final now = {for (final c in await a.getTextChunks(docId)) c.id: c};
    return saved.every((c) {
      final n = now[c.id];
      return n != null && n.text == c.text && n.charStart == c.charStart;
    });
  }
}

BookText _bookTextFromJson(Object? j) =>
    BookText.fromJson(j as Map<String, dynamic>);
