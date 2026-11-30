import 'package:flutter/material.dart';

import '../app.dart';
import '../protocol/models.dart';
import '../storage/chunk_store.dart' show BookManifest;
import '../storage/download.dart';
import 'logic/left_off.dart';
import 'logic/timeline_map.dart';
import 'player_host.dart';

final _maps = <String, Future<TimelineMap?>>{};

Future<TimelineMap?> timelineMapFor(Download d) =>
    _maps.putIfAbsent(d.exportId, () async {
      final t = await loadTimeline(d.timelinePath);
      return t == null ? null : TimelineMap(t);
    });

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
                : ListenableBuilder(
                    listenable: live,
                    builder: (_, _) => text(),
                  );
          },
        );
      },
    );
  }
}

final _manifestMaps = <String, (double, TimelineMap)>{};

TimelineMap _mapForManifest(BookManifest m) {
  // Keyed by what the map is built from (how many durations and their sum):
  // a count alone would miss a duration that was refreshed in place.
  final key =
      m.durations.length + m.durations.values.fold<double>(0, (a, b) => a + b);
  final c = _manifestMaps[m.docId];
  if (c != null && c.$1 == key) return c.$2;
  final map = streamMapFor(m.chunks, m.durationList);
  _manifestMaps[m.docId] = (key, map);
  return map;
}

/// Rebuilds [builder] with a download's listening position: the live one when
/// this book is the one playing, otherwise where playback would start (the
/// phone's saved position, or the desktop's when that is newer -- the same
/// decision the player makes; null = never played), plus its chapter map
/// (null until loaded / when absent).
///
/// [doc] is the desktop's current view of the book, null when unknown or not
/// connected. A saved-parts book ([download] is the stream stand-in) gets its
/// map from [manifest].
class ListeningState extends StatelessWidget {
  const ListeningState({
    super.key,
    required this.download,
    required this.builder,
    this.doc,
    this.manifest,
  });
  final Download download;
  final DocSummary? doc;
  final BookManifest? manifest;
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
          final saved = host.store.position(download.exportId);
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
            : ListenableBuilder(
                listenable: live,
                builder: (_, _) => inner(map),
              );
        if (isStream) {
          return wrap(manifest == null ? null : _mapForManifest(manifest!));
        }
        return FutureBuilder<TimelineMap?>(
          future: timelineMapFor(download),
          builder: (context, snap) => wrap(snap.data),
        );
      },
    );
  }
}
