import 'package:flutter/material.dart';

import '../app.dart';
import '../logic/history.dart';
import '../protocol/models.dart';
import 'logic/timeline_map.dart';
import 'player_controller.dart';
import 'player_entry.dart';
import 'player_host.dart';

/// Bar above the navigation bar while a book is loaded.
class MiniPlayer extends StatelessWidget {
  const MiniPlayer({super.key, this.safeBottom = false});

  /// Pad for the system bottom inset (screens without a navigation bar).
  final bool safeBottom;

  @override
  Widget build(BuildContext context) {
    final host = Deps.of(context).player;
    if (host == null) return const SizedBox.shrink();
    return ListenableBuilder(
      listenable: host,
      builder: (context, _) {
        final c = host.current;
        if (c == null) return const SizedBox.shrink();
        return _Bar(host: host, c: c, safeBottom: safeBottom);
      },
    );
  }
}

class _Bar extends StatelessWidget {
  const _Bar({required this.host, required this.c, this.safeBottom = false});
  final bool safeBottom;
  final PlayerHost host;
  final PlayerController c;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    return ListenableBuilder(
      listenable: c,
      builder: (context, _) {
        final frac = c.durationMs > 0
            ? (c.positionMs / c.durationMs).clamp(0.0, 1.0)
            : 0.0;
        return Material(
          key: const Key('mini-player'),
          color: cs.secondaryContainer,
          child: SafeArea(
            top: false,
            bottom: safeBottom,
            child: InkWell(
              onTap: () => showPlayer(context, c),
              child: Column(
                mainAxisSize: MainAxisSize.min,
                children: [
                  LinearProgressIndicator(value: frac, minHeight: 2),
                  Padding(
                    padding: const EdgeInsets.only(left: 16),
                    child: Row(
                      children: [
                        Expanded(
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Text(
                                c.download.docTitle,
                                maxLines: 1,
                                overflow: TextOverflow.ellipsis,
                              ),
                              Text(
                                miniSubtitle(
                                  positionMs: c.positionMs,
                                  playing: c.playing,
                                  loading: c.loading,
                                  isStream: c.isStream,
                                  map: c.map,
                                  doc: c.knownDoc,
                                ),
                                key: const Key('mini-subtitle'),
                                maxLines: 1,
                                overflow: TextOverflow.ellipsis,
                                style: Theme.of(context).textTheme.bodySmall,
                              ),
                            ],
                          ),
                        ),
                        IconButton(
                          key: const Key('mini-play-pause'),
                          tooltip: c.playing ? 'Pause' : 'Play',
                          icon: Icon(
                            c.playing ? Icons.pause : Icons.play_arrow,
                          ),
                          onPressed: c.loading ? null : c.togglePlay,
                        ),
                        IconButton(
                          key: const Key('mini-close'),
                          tooltip: 'Stop',
                          icon: const Icon(Icons.close),
                          onPressed: host.close,
                        ),
                      ],
                    ),
                  ),
                ],
              ),
            ),
          ),
        );
      },
    );
  }
}

/// "1:30:36 · Chapter title": the time first, so ellipsizing the end of a
/// long chapter title never cuts the time.
String miniWhere(int ms, TimelineMap? map) {
  final ch = map?.chapterTitleAt(ms);
  return [formatHms(ms), if (ch != null && ch.isNotEmpty) ch].join(' · ');
}

/// The mini player's second line. Never "Not started" for a book that has
/// progress on the desktop, and "Connecting..." while a streamed book waits
/// for the desktop.
String miniSubtitle({
  required int positionMs,
  required bool playing,
  required bool loading,
  required bool isStream,
  required TimelineMap? map,
  required DocSummary? doc,
}) {
  if (positionMs > 0) {
    return '${playing ? 'Playing' : 'Paused'} · ${miniWhere(positionMs, map)}';
  }
  final progress = doc != null && hasDesktopHistory(doc)
      ? progressText(doc)
      : null;
  if (loading) {
    final head = isStream ? 'Connecting…' : 'Loading…';
    return progress == null ? head : '$head · $progress';
  }
  return progress ?? 'Not started';
}
