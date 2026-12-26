import 'dart:async';
import 'dart:isolate';
import 'dart:math' as math;

import 'package:flutter/foundation.dart';

import '../protocol/book_text.dart';
import '../protocol/text_models.dart';
import 'logic/read_along.dart';
import 'logic/timeline_map.dart';
import 'text_source.dart';

enum TextStatus { loading, ready, unavailable }

/// The book text of the player plus the word timings fetched lazily around
/// the playing chunk. Owned by the player controller.
class ReadAlongModel extends ChangeNotifier {
  ReadAlongModel(this.source, {this.onlyTimelineChunks = false});

  final TextSource source;

  /// Show only chunks present in the timeline (an export).
  final bool onlyTimelineChunks;

  TextStatus status = TextStatus.loading;
  ReadAlongIndex? index;

  /// Chapters + exact sentence ranges once known (null: regex sentences).
  BookText? book;
  bool _closed = false;
  bool _loading = false;

  final _words = <String, List<ChunkWord>>{};
  final _inFlight = <String>{};
  final _retryAt = <String, DateTime>{};

  Future<void> load(TimelineMap? map) async {
    if (_loading || _closed) return;
    _loading = true;
    status = TextStatus.loading;
    notifyListeners();
    try {
      final bookF = source.loadBookText().then<BookText?>(
        (b) => b,
        onError: (Object _) => null,
      );
      final chunks = await source.loadChunks();
      if (_closed) return;
      final ids = onlyTimelineChunks && map != null && map.hasSegments
          ? {for (final s in map.segments) s.chunkId}
          : null;
      // The exact ranges are worth a short wait (a saved copy is instant);
      // a slow desktop shows the text first and upgrades it when they land.
      final b = await bookF.timeout(
        const Duration(seconds: 2),
        onTimeout: () => null,
      );
      if (_closed) return;
      book = b;
      final idx = await buildReadAlongIndex(chunks, onlyIds: ids, book: b);
      if (_closed) return;
      if (idx.entries.isEmpty) throw TextUnavailable();
      index = idx;
      status = TextStatus.ready;
      if (b == null) {
        unawaited(
          bookF.then((late) async {
            if (late == null || _closed) return;
            final better = await buildReadAlongIndex(
              chunks,
              onlyIds: ids,
              book: late,
            );
            if (_closed) return;
            book = late;
            index = better;
            notifyListeners();
          }),
        );
      }
    } catch (_) {
      if (_closed) return;
      status = TextStatus.unavailable;
    } finally {
      _loading = false;
    }
    notifyListeners();
  }

  Map<String, List<int>>? _entriesOf;
  ReadAlongIndex? _entriesFor;

  /// The whole text of sentence [id], which can run on into the next entry;
  /// null when it is not in the text shown.
  String? sentenceText(String id) {
    final idx = index, range = book?.sentences[id];
    if (idx == null || range == null) return null;
    if (!identical(idx, _entriesFor)) {
      _entriesFor = idx;
      final of = _entriesOf = {};
      for (final (i, e) in idx.entries.indexed) {
        for (final s in e.chunk.sentenceIds) {
          (of[s] ??= []).add(i);
        }
      }
    }
    final out = StringBuffer();
    var at = range.start;
    for (final i in _entriesOf![id] ?? const <int>[]) {
      final e = idx.entries[i], from = e.chunk.charStart;
      final start = math.max(at, from);
      final end = math.min(range.end, e.chunk.charEnd);
      if (end <= start) continue;
      out
        ..write(' ' * (start - at)) // what separates the two entries
        ..write(
          e.chunk.text.substring(
            e.codePoints.unit(start - from),
            e.codePoints.unit(end - from),
          ),
        );
      at = end;
    }
    return out.isEmpty ? null : out.toString();
  }

  List<ChunkWord>? wordsFor(String chunkId) => _words[chunkId];

  /// The timings of a part, as soon as a phone voice has read it.
  void setWords(String chunkId, List<ChunkWord> words) {
    if (_closed || words.isEmpty) return;
    _words.remove(chunkId);
    _words[chunkId] = words;
    if (_words.length > 24) _words.remove(_words.keys.first);
    notifyListeners();
  }

  /// Another voice reads the book from now on.
  void forgetWords() {
    _words.clear();
    _retryAt.clear();
    if (!_closed) notifyListeners();
  }

  /// Starts fetching timings for [ids] that are neither held nor in flight
  /// (a chunk that was not ready is asked again after a few seconds).
  void prefetchWords(Iterable<String> ids) {
    for (final id in ids) {
      if (_words.containsKey(id) || _inFlight.contains(id)) continue;
      final r = _retryAt[id];
      if (r != null && DateTime.now().isBefore(r)) continue;
      _inFlight.add(id);
      unawaited(_fetch(id));
    }
  }

  Future<void> _fetch(String id) async {
    try {
      final w = await source.loadWords(id);
      if (w != null && w.isNotEmpty) {
        _words[id] = w;
        if (_words.length > 24) _words.remove(_words.keys.first);
        if (!_closed) notifyListeners();
      } else {
        _retryAt[id] = DateTime.now().add(const Duration(seconds: 4));
      }
    } catch (_) {
      _retryAt[id] = DateTime.now().add(const Duration(seconds: 10));
    } finally {
      _inFlight.remove(id);
    }
  }

  @override
  void dispose() {
    _closed = true;
    super.dispose();
  }
}

/// Books with more chunks than this get their text index built on a helper
/// isolate (sentence splitting for thousands of chunks takes several
/// frames).
const kOffloadChunks = 800;

/// [ReadAlongIndex] for [chunks], off the UI isolate for a big book.
Future<ReadAlongIndex> buildReadAlongIndex(
  List<TextChunk> chunks, {
  Set<String>? onlyIds,
  BookText? book,
}) {
  if (chunks.length < kOffloadChunks) {
    return Future.value(ReadAlongIndex(chunks, onlyIds: onlyIds, book: book));
  }
  return Isolate.run(
    () => ReadAlongIndex(chunks, onlyIds: onlyIds, book: book),
  );
}
