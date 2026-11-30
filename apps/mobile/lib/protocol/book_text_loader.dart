import 'dart:convert';
import 'dart:io';

import 'book_text.dart';
import 'kotoba_api.dart';
import '../storage/json_file.dart';

/// Loads a book's [BookText] once (the desktop's text.json is large): from
/// the on-disk copy when there is one, else from the desktop (and saved for
/// offline when [cachePath] is given). Shared by the text view and the stream
/// chapters. A failed load is not remembered, so it is retried next time.
class BookTextLoader {
  BookTextLoader({required this.api, required this.docId, this.cachePath});
  final KotobaApi? Function() api;
  final String docId;
  final String? cachePath;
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
          if (!b.isEmpty) {
            // A copy from before pictures were kept is refreshed when the
            // desktop is there; else it still serves chapters and sentences.
            if (b.hasImageInfo || api() == null) return b;
            old = b;
          }
        }
      } catch (_) {}
    }
    final a = api();
    if (a == null) return old;
    try {
      final b = await a.getBookText(docId);
      if (b.isEmpty) return old;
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
}

BookText _bookTextFromJson(Object? j) =>
    BookText.fromJson(j as Map<String, dynamic>);
