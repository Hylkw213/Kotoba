import 'dart:typed_data';

import '../storage/chunk_store.dart';

import 'book_text.dart';
import 'book_text_loader.dart';
import 'kotoba_api.dart';
import 'models.dart';
import 'text_models.dart';

/// The desktop has no usable connection right now (not paired / not
/// connected / request failed at transport level).
class StreamOffline implements Exception {
  StreamOffline([this.cause]);
  final Object? cause;
  @override
  String toString() => 'StreamOffline($cause)';
}

/// The desktop gave up synthesizing a chunk (410).
class ChunkFailed implements Exception {
  ChunkFailed(this.chunkId);
  final String chunkId;
  @override
  String toString() => 'ChunkFailed($chunkId)';
}

/// The next chunk is not saved on this phone and the desktop is out of reach
/// (the saved part of a downloaded book ends here).
class ChunkNotSaved implements Exception {
  ChunkNotSaved(this.chunkId);
  final String chunkId;
  @override
  String toString() => 'ChunkNotSaved($chunkId)';
}

/// What a streamed book needs from the desktop.
class StreamBook {
  const StreamBook(this.chunks, this.durationsS);
  final List<StreamChunk> chunks;

  /// Seconds per chunk index; null = not synthesized.
  final List<double?> durationsS;

  /// The playable part of a book: [all] chunks (in reading order) without the
  /// skipped ones, and [durations] (indexed like [all]) cut to match. The
  /// desktop numbers durations by position in the full chunk list.
  factory StreamBook.playable(List<StreamChunk> all, List<double?> durations) =>
      StreamBook([
        for (final c in all)
          if (!c.skipped) c,
      ], skipDurations(all, durations));

  /// [durations] without the entries of skipped chunks.
  static List<double?> skipDurations(
    List<StreamChunk> all,
    List<double?> durations,
  ) => [
    for (var i = 0; i < all.length; i++)
      if (!all[i].skipped) i < durations.length ? durations[i] : null,
  ];
}

/// The desktop side of streaming playback. Tests substitute a fake.
abstract class ChunkSource {
  Future<StreamBook> open();
  Future<List<double?>> durations();

  /// Chapters of the book; null when the desktop cannot say (older version,
  /// offline). Playback never waits on it.
  Future<BookText?> bookText() async => null;

  /// Opus bytes, or null while the chunk is not synthesized. Throws
  /// [StreamOffline] on connection problems, [ChunkFailed] on a 410 and
  /// [WaitsForCard] when it can't be made yet.
  Future<Uint8List?> chunkAudio(String chunkId);
  Future<void> prioritize(List<String> chunkIds);

  /// The listener paused or closed the book: what [prioritize] asked for is
  /// no longer needed first, and the desktop goes back to its queue.
  Future<void> release();
}

/// A [ChunkSource] with some chunks saved on the phone: while the desktop is
/// out of reach, playback goes on past a part that isn't saved to the next
/// one that is.
abstract interface class SavedChunks {
  /// Index (into the chunks [ChunkSource.open] returned) of the first chunk
  /// at or after [from] that plays without the desktop; null when none does.
  Future<int?> nextSaved(int from);
}

/// A [ChunkSource] that knows which voice its audio is in (`engine/voice`),
/// once opened; null before that.
abstract interface class VoicedSource {
  String? get voice;
}

/// A source whose book can still get longer on the computer.
abstract interface class GrowingSource {
  bool get growing;
}

/// A book without any prepared audio, on the phone or elsewhere: only its
/// text is there, for the phone's voice.
class TextOnlySource implements ChunkSource {
  const TextOnlySource(this.book);
  final BookTextLoader book;

  @override
  Future<StreamBook> open() async => throw StreamOffline('no audio');
  @override
  Future<List<double?>> durations() async => throw StreamOffline('no audio');
  @override
  Future<BookText?> bookText() => book.load();
  @override
  Future<Uint8List?> chunkAudio(String chunkId) async =>
      throw ChunkNotSaved(chunkId);
  @override
  Future<void> prioritize(List<String> chunkIds) async {}
  @override
  Future<void> release() async {}
}

/// [ChunkSource] over the (pooled, bearer-authenticated) [KotobaApi]. The api
/// is looked up per call so a reconnect (new api object) is picked up.
class ApiChunkSource implements ChunkSource, VoicedSource, GrowingSource {
  ApiChunkSource({
    required this.api,
    required this.doc,
    this.onTransportError,
    this.onMoreText,
    this.book,
  });

  /// Shared with the text view, so text.json is fetched once.
  final BookTextLoader? book;

  final KotobaApi? Function() api;
  final DocSummary doc;
  final void Function(Object error)? onTransportError;

  /// The book got longer on the computer since it was opened: one without an
  /// ebook is written down while its audiobook is listened to.
  final void Function()? onMoreText;
  String? _e, _v;

  @override
  bool get growing => _growing;
  bool _growing = false;

  @override
  String? get voice => _e == null || _v == null ? null : '$_e/$_v';

  /// Every chunk of the book, skipped ones included (durations are indexed
  /// by position in this list).
  List<StreamChunk>? _all;

  KotobaApi _need() {
    final a = api();
    if (a == null) throw StreamOffline('not connected');
    return a;
  }

  Future<T> _guard<T>(Future<T> Function(KotobaApi a) f) async {
    final a = _need();
    try {
      return await f(a);
    } on ApiException {
      rethrow;
    } on ChunkFailed {
      rethrow;
    } on WaitsForCard {
      rethrow;
    } on StreamOffline {
      rethrow;
    } catch (e) {
      onTransportError?.call(e);
      throw StreamOffline(e);
    }
  }

  Future<void> _engine(KotobaApi a) async {
    if (_e != null && _v != null) return;
    var e = doc.engineId, v = doc.voiceId;
    if (e == null || v == null) {
      final fresh = await a.getDoc(doc.id);
      e = fresh.engineId;
      v = fresh.voiceId;
    }
    if (e == null || v == null) {
      throw ApiException(409, 'This book has no voice selected yet.');
    }
    _e = e;
    _v = v;
  }

  @override
  Future<StreamBook> open() => _guard((a) async {
    // The voice may have changed on the computer since [doc] was read (or
    // [doc] came from a saved copy): the computer's current one counts.
    try {
      final fresh = await a.getDoc(doc.id);
      _growing = fresh.textGrowing;
      if (fresh.engineId != null && fresh.voiceId != null) {
        _e = fresh.engineId;
        _v = fresh.voiceId;
      }
    } on ApiException {
      // _engine below decides
    }
    await _engine(a);
    final chunks = await a.getChunks(doc.id);
    final d = await a.getDurations(doc.id, _e!, _v!);
    _all = chunks;
    return StreamBook.playable(chunks, d);
  });

  @override
  Future<BookText?> bookText() async => book?.load();

  @override
  Future<List<double?>> durations() => _guard((a) async {
    await _engine(a);
    // Asked first: what it says is done by then is in the lengths.
    final more = _growing && (await a.getDoc(doc.id)).textGrowing;
    final d = await a.getDurations(doc.id, _e!, _v!);
    _growing = more;
    final all = _all;
    if (all != null && d.length > all.length) onMoreText?.call();
    return all == null ? d : StreamBook.skipDurations(all, d);
  });

  @override
  Future<Uint8List?> chunkAudio(String chunkId) => _guard((a) async {
    await _engine(a);
    try {
      final bytes = await a.chunkAudio(doc.id, chunkId, _e!, _v!);
      if (bytes == null && a.waitsForCard.contains(_e)) throw WaitsForCard();
      return bytes;
    } on ApiException catch (e) {
      if (e.gone) throw ChunkFailed(chunkId);
      // 5xx / 401 etc.: treat like an unreachable desktop and retry.
      throw StreamOffline(e);
    }
  });

  @override
  Future<void> prioritize(List<String> chunkIds) =>
      _guard((a) => a.prioritizeChunks(doc.id, chunkIds));

  @override
  Future<void> release() async {
    final a = api();
    if (a == null) return;
    try {
      await a.pauseSynthesis(doc.id);
    } catch (_) {
      // Offline or an older desktop: the mark runs out by itself.
    }
  }
}

/// Plays a (partly) downloaded book: chunks saved on the phone are read from
/// disk, the others come from [remote] (the desktop) while it is reachable.
/// Without the desktop the book opens from its saved chunk list, every saved
/// chunk plays, and a missing one throws [ChunkNotSaved]: the player skips to
/// the next saved one ([SavedChunks]), or, past the last, waits with a clear
/// message and carries on by itself once the desktop is back.
///
/// A whole book on the phone plays from the phone also after its voice was
/// changed on the computer: the saved voice is replaced only once the new one
/// is complete here ([ChunkStore.promote]).
class LocalFirstChunkSource
    implements ChunkSource, SavedChunks, VoicedSource, GrowingSource {
  LocalFirstChunkSource({
    required this.store,
    required this.docId,
    this.remote,
    this.book,
  });

  final ChunkStore store;
  final String docId;

  /// The desktop side; null when the book has no connection (tests, or no
  /// pairing).
  final ChunkSource? remote;

  /// Chapters; usually the loader that reads the saved `text.json` first.
  final BookTextLoader? book;

  BookManifest? _m;

  /// The chunks being played (the desktop's list once it was reachable,
  /// else the saved one); durations are cut to match.
  List<StreamChunk> _chunks = const [];
  bool _remoteOpened = false;

  /// Where the saved parts being played are: the book's own folder, or that
  /// of the voice still coming in ([ChunkStore.replacementId]). Null when
  /// none of them are in the voice being played (no mixing of voices).
  String? _folder;

  /// Parts of [_chunks] whose saved audio is of another text: the computer
  /// read the book again, and an id is only a place in it.
  Set<String> _other = const {};
  int _seen = 0; // [ChunkStore.changes] at [_look]

  /// Compares what is saved with [_chunks], again after the download changed
  /// it underneath.
  Future<void> _look() async {
    final folder = _folder;
    if (folder == null) return;
    final now = store.changes(folder), playing = _m;
    if (now == _seen && playing != null) return;
    final m = await store.manifest(folder);
    if (_folder != folder) return;
    _seen = now;
    if (m == null || playing != null && _voiceOf(m) != _voiceOf(playing)) {
      _folder = null; // gone, or in another voice than is playing
      return;
    }
    _m = m;
    _other = _otherText(m, _chunks);
  }

  static Set<String> _otherText(BookManifest m, List<StreamChunk> chunks) {
    final mine = {for (final c in m.chunks) c.id: c};
    return {
      for (final c in chunks)
        if (!(mine[c.id]?.sameAudio(c) ?? false)) c.id,
    };
  }

  /// Plays the saved copy alone, as the computer has another voice or text
  /// now.
  bool _savedOnly = false;

  /// The voice being played: the saved one, or the computer's when that has
  /// changed and the saved copy isn't complete.
  @override
  String? get voice {
    final r = remote, m = _m;
    if (_folder != docId && _remoteOpened && r is VoicedSource) {
      return (r as VoicedSource).voice;
    }
    return m == null ? null : _voiceOf(m);
  }

  Future<BookManifest> _manifest() async {
    final m = _m ?? await store.manifest(_folder ?? docId);
    if (m == null) throw StreamOffline('no saved copy');
    return _m = m;
  }

  /// Duration of each of [chunks] that is saved on the phone (from the
  /// manifest or the store's in-memory index, else once from the chunk's own
  /// file); null for the others. No per-chunk file IO in the steady state.
  Future<List<double?>> _localDurations(List<StreamChunk> chunks) async {
    await _look();
    final folder = _folder;
    if (folder == null) return List.filled(chunks.length, null);
    final m = await _manifest();
    final idx = await store.savedIndex(folder);
    final out = <double?>[];
    for (final c in chunks) {
      if (!idx.ids.contains(c.id) || _other.contains(c.id)) {
        out.add(null);
        continue;
      }
      var d = m.durations[c.id] ?? idx.durations[c.id];
      if (d == null && idx.metaRead.add(c.id)) {
        d = (await store.readMeta(folder, c.id))?.durationS;
        if (d != null) idx.durations[c.id] = d;
      }
      out.add(d);
    }
    return out;
  }

  Future<List<double?>> _merge(List<double?> remoteCut) async {
    final local = await _localDurations(_chunks);
    return [
      for (var i = 0; i < _chunks.length; i++)
        (i < remoteCut.length ? remoteCut[i] : null) ?? local[i],
    ];
  }

  @override
  Future<StreamBook> open() async {
    _folder = docId;
    _savedOnly = false;
    _other = const {};
    _m = null;
    _seen = store.changes(docId);
    final m = await _manifest();
    final r = remote;
    if (r != null) {
      try {
        // The desktop's list is the newest; its durations are topped up with
        // what is saved here.
        final b = await r.open();
        final v = r is VoicedSource ? (r as VoicedSource).voice : null;
        final otherVoice = v != null && v != _voiceOf(m);
        final other = _otherText(m, b.chunks);
        // Not when the book only got longer: then the rest is streamed.
        final now = {for (final c in b.chunks) c.id};
        final changed =
            m.playable.any((c) => !now.contains(c.id)) ||
            m.chunks.any((c) => other.contains(c.id));
        if (otherVoice || changed) {
          final have = (await store.savedIndex(docId)).ids;
          if (m.playable.isNotEmpty &&
              m.playable.every((c) => have.contains(c.id))) {
            _savedOnly = true;
            _chunks = m.playable;
            return StreamBook(_chunks, await _localDurations(_chunks));
          }
        }
        _other = other;
        if (otherVoice) {
          final next = ChunkStore.replacementId(docId);
          _seen = store.changes(next);
          final n = await store.manifest(next);
          final usable = n != null && _voiceOf(n) == v;
          _folder = usable ? next : null;
          _m = usable ? n : null;
          if (usable) _other = _otherText(n, b.chunks);
        }
        _chunks = b.chunks;
        _remoteOpened = true;
        return StreamBook(_chunks, await _merge(b.durationsS));
      } on StreamOffline {
        // fall through to the saved copy
      } on ApiException {
        // e.g. the book is gone from the desktop: the saved copy still plays
      }
    }
    _chunks = m.playable;
    return StreamBook(_chunks, await _localDurations(_chunks));
  }

  @override
  bool get growing {
    final r = remote;
    return _remoteOpened && r is GrowingSource && (r as GrowingSource).growing;
  }

  static String _voiceOf(BookManifest m) => '${m.engineId}/${m.voiceId}';

  @override
  Future<List<double?>> durations() async {
    final r = remote;
    // Only a desktop list that was opened lines up with [_chunks].
    if (r != null && _remoteOpened) {
      try {
        return await _merge(await r.durations());
      } on StreamOffline {
        // saved ones only
      } on ApiException {
        // likewise
      }
    }
    return _localDurations(_chunks);
  }

  @override
  Future<BookText?> bookText() async => book?.load();

  @override
  Future<Uint8List?> chunkAudio(String chunkId) async {
    await _look();
    final folder = _folder;
    final saved = folder == null || _other.contains(chunkId)
        ? null
        : await store.readOpus(folder, chunkId);
    if (saved != null) return saved;
    final r = remote;
    if (r == null || _savedOnly) throw ChunkNotSaved(chunkId);
    try {
      return await r.chunkAudio(chunkId);
    } on StreamOffline {
      throw ChunkNotSaved(chunkId);
    }
  }

  /// The saved word timings of a chunk, in the voice being played.
  Future<List<ChunkWord>?> words(String chunkId) async {
    await _look();
    final folder = _folder;
    return folder == null || _other.contains(chunkId)
        ? null
        : store.readWords(folder, chunkId);
  }

  @override
  Future<int?> nextSaved(int from) async {
    await _look();
    final folder = _folder;
    if (folder == null) return null;
    final idx = await store.savedIndex(folder);
    for (var i = from < 0 ? 0 : from; i < _chunks.length; i++) {
      final id = _chunks[i].id;
      if (idx.ids.contains(id) && !_other.contains(id)) return i;
    }
    return null;
  }

  @override
  Future<void> release() async => remote?.release();

  @override
  Future<void> prioritize(List<String> chunkIds) async {
    final r = remote;
    if (r == null || _savedOnly) return;
    await _look();
    final folder = _folder;
    final idx = folder == null ? null : await store.savedIndex(folder);
    final missing = [
      for (final id in chunkIds)
        if (idx == null || !idx.ids.contains(id) || _other.contains(id)) id,
    ];
    if (missing.isEmpty) return;
    try {
      await r.prioritize(missing);
    } on StreamOffline {
      // Offline: nothing to ask; the missing-chunk message covers it.
    }
  }
}
