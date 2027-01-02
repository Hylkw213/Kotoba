import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';

import '../deps.dart';
import '../protocol/models.dart';
import '../state/chunk_downloader.dart' show BookDownloader;
import '../storage/chunk_store.dart' show BookManifest;
import '../storage/download.dart';
import 'logic/left_off.dart';
import 'logic/timeline_map.dart';
import 'player_host.dart';
import 'player_store.dart' show SavedPosition;
import 'when_changed.dart';

/// How many books' timeline maps are kept. The Library builds only the
/// cards on screen; a map per saved book, kept for good, added up to
/// tens of MB with a big library.
const keptTimelineMaps = 12;

/// [key]'s entry of [cache], now the most recently used one.
V? _recall<V>(Map<String, V> cache, String key) {
  final v = cache.remove(key);
  if (v != null) cache[key] = v;
  return v;
}

/// Puts [value] in [cache] as its most recently used entry, dropping the
/// least recently used ones beyond [keptTimelineMaps]. (A map literal keeps
/// insertion order.)
V _remember<V>(Map<String, V> cache, String key, V value) {
  cache.remove(key);
  cache[key] = value;
  while (cache.length > keptTimelineMaps) {
    cache.remove(cache.keys.first);
  }
  return value;
}

final _maps = <String, Future<TimelineMap?>>{};

Future<TimelineMap?> timelineMapFor(Download d) =>
    _recall(_maps, d.exportId) ??
    _remember(_maps, d.exportId, () async {
      final t = await loadTimeline(d.timelinePath);
      return t == null ? null : TimelineMap(t, partial: !d.isWhole);
    }());

/// "Left off at CHAPTER · TIME" / "Not started" for a downloaded book.
/// Uses the live controller when this book is the one playing, otherwise the
/// saved position.
class LeftOffText extends StatelessWidget {
  const LeftOffText(
    this.download, {
    super.key,
    this.style,
    this.prefix = '',
    this.listening = false,
  });
  final Download download;
  final TextStyle? style;
  final String prefix;

  /// "Listening: CHAPTER · TIME left off" instead of "Left off at ...".
  final bool listening;

  @override
  Widget build(BuildContext context) {
    final host = Deps.of(context).player;
    if (host == null) return const SizedBox.shrink();
    return ListenableBuilder(
      listenable: host,
      builder: (context, _) {
        final cur = host.current;
        final live = cur != null && cur.download.exportId == download.exportId
            ? cur
            : null;
        return FutureBuilder<TimelineMap?>(
          future: timelineMapFor(download),
          builder: (context, snap) {
            Widget text() {
              final ms =
                  live?.positionMs ??
                  host.store.position(download.exportId)?.msOn(snap.data);
              return Text(
                prefix +
                    (listening
                        ? listeningSubtitle(ms, snap.data)
                        : leftOffSubtitle(ms, snap.data)),
                key: const Key('left-off-subtitle'),
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: style,
              );
            }

            return live == null
                ? text()
                : WhenChanged(
                    listenable: live,
                    keyOf: () => live.positionMs ~/ 1000,
                    builder: (_) => text(),
                  );
          },
        );
      },
    );
  }
}

/// A saved-parts book's timeline map: built from its chunk list in memory
/// while it downloads, read from disk once it is complete.
class _PartsMap {
  _PartsMap(this.key);

  /// What it was built from (see [partsMapFor]).
  final Object key;
  late final Future<TimelineMap?> future;

  /// Set once [future] is done, so a rebuild shows it right away.
  TimelineMap? map;
}

final _partsMaps = <String, _PartsMap>{};

/// [docId]'s timeline map, from [live] (its chunk list while it downloads)
/// or else from [read] (from disk). A live map is keyed by what it is built
/// from (how many durations and their sum: a count alone would miss a
/// duration refreshed in place); one read from disk by [voice]: which saved
/// copy it is (see [savedCopyKey]).
@visibleForTesting
Future<TimelineMap?> partsMapFor(
  String docId,
  BookManifest? live,
  Future<BookManifest?> Function()? read, {
  String? voice,
}) => _partsMapFor(docId, live, read, voice).future;

_PartsMap _partsMapFor(
  String docId,
  BookManifest? live,
  Future<BookManifest?> Function()? read,
  String? voice,
) {
  final Object key = live == null
      ? 'saved:$voice'
      : live.durations.length +
            live.durations.values.fold<double>(0, (a, b) => a + b);
  final c = _recall(_partsMaps, docId);
  if (c != null && c.key == key) return c;
  final e = _PartsMap(key);
  if (live != null) {
    final map = e.map = streamMapFor(live.chunks, live.durationList);
    e.future = SynchronousFuture(map);
  } else if (read == null) {
    e.future = SynchronousFuture(null); // nothing to build it from (yet)
    return e;
  } else {
    e.future = () async {
      final m = await read();
      if (m == null) {
        // Not saved (yet): ask again next time.
        if (identical(_partsMaps[docId], e)) _partsMaps.remove(docId);
        return null;
      }
      return e.map = streamMapFor(m.chunks, m.durationList);
    }();
  }
  return _remember(_partsMaps, docId, e);
}

/// Tells [b]'s saved copies apart: another voice, another text or more parts
/// have other lengths. While a new one comes in, the old one plays.
String savedCopyKey(BookDownloader b) {
  final own = b.replacing || b.newVoiceReady
      ? b.bytesOnPhone - b.progress.bytes
      : b.progress.bytes;
  return '${b.doc?.engineId}/${b.doc?.voiceId}:$own';
}

/// Rebuilds [builder] with a download's listening position: the live one when
/// this book is the one playing, otherwise where playback would start (the
/// phone's saved position, or the desktop's when that is newer -- the same
/// decision the player makes; null = never played), plus its chapter map
/// (null until loaded / when absent).
///
/// [doc] is the desktop's current view of the book, null when unknown or not
/// connected. A saved-parts book ([download] is the stream stand-in) gets its
/// map from [manifest] while it downloads, else from [readManifest].
class ListeningState extends StatelessWidget {
  const ListeningState({
    super.key,
    required this.download,
    required this.builder,
    this.doc,
    this.manifest,
    this.readManifest,
    this.voice,
  });
  final Download download;
  final DocSummary? doc;
  final BookManifest? manifest;
  final Future<BookManifest?> Function()? readManifest;

  /// Which saved copy it is ([savedCopyKey]).
  final String? voice;
  final Widget Function(BuildContext context, int? ms, TimelineMap? map)
  builder;

  @override
  Widget build(BuildContext context) {
    final host = Deps.of(context).player;
    if (host == null) return builder(context, null, null);
    return ListenableBuilder(
      listenable: host,
      builder: (context, _) {
        final cur = host.current;
        final live = cur != null && cur.download.exportId == download.exportId
            ? cur
            : null;
        final isStream = download.format == 'stream';
        Widget inner(TimelineMap? map) {
          final saved = host.store.placeIn(download, map);
          final ms =
              live?.positionMs ??
              restingPositionMs(
                isStream: isStream,
                map: map,
                doc: doc,
                localMs: saved?.msOn(map),
                localUpdatedAt: saved?.updatedAt,
              );
          return builder(context, ms, map);
        }

        Widget wrap(TimelineMap? map) => live == null
            ? inner(map)
            : WhenChanged(
                listenable: live,
                keyOf: () => live.positionMs ~/ 1000,
                builder: (_) => inner(map),
              );
        if (isStream) {
          final e = _partsMapFor(download.docId, manifest, readManifest, voice);
          if (e.map != null) return wrap(e.map);
          return FutureBuilder<TimelineMap?>(
            future: e.future,
            builder: (context, snap) => wrap(snap.data),
          );
        }
        return FutureBuilder<TimelineMap?>(
          future: timelineMapFor(download),
          builder: (context, snap) => wrap(snap.data),
        );
      },
    );
  }
}

/// How far (0-1) [position] is into a book, 1 at its last sentence (the phone
/// voice keeps only where that began), from the timeline on this phone:
/// [download]'s file timeline, or (a book saved in parts, [parts] non-null)
/// its chunk list. Null when the length isn't known, and for a file with only
/// some chapters (how far that one is says little about the book).
Future<double?> phoneProgress(
  Download download,
  SavedPosition position, {
  BookDownloader? parts,
}) async {
  if (!download.isWhole) return null;
  final map = parts != null
      ? await _partsMapFor(
          download.docId,
          parts.manifest,
          parts.readManifest,
          savedCopyKey(parts),
        ).future
      : await timelineMapFor(download);
  final total = map?.timeline.durationMs ?? 0;
  if (map == null || total <= 0) return null;
  final sid = position.sentenceId;
  if (sid != null && map.endsWith(sid)) return 1;
  return (position.msOn(map) / total).clamp(0.0, 1.0);
}
