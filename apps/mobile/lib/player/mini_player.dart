import 'dart:async';

import 'package:flutter/material.dart';

import '../deps.dart';
import '../connect/connect_ui.dart';
import '../logic/history.dart';
import '../protocol/models.dart';
import '../widgets/cover.dart';
import 'logic/timeline_map.dart';
import 'player_controller.dart';
import 'player_screen.dart';
import 'player_host.dart';
import 'when_changed.dart';
import '../ui/ui.dart';
import '../theme/tokens.dart';

/// Bar above the navigation bar while a book is loaded.
class MiniPlayer extends StatelessWidget {
  const MiniPlayer({super.key, this.safeBottom = false});

  /// Pad for the system bottom inset (screens without a navigation bar).
  final bool safeBottom;

  @override
  Widget build(BuildContext context) {
    final deps = Deps.of(context);
    final host = deps.player;
    if (host == null) return const SizedBox.shrink();
    return ListenableBuilder(
      listenable: Listenable.merge([host, ?deps.connect]),
      builder: (context, _) {
        final c = host.current;
        if (c == null) return const SizedBox.shrink();
        // The desktop is the active device: its bar takes this one's place.
        if (deps.connect?.desktopActive ?? false) {
          return const SizedBox.shrink();
        }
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

  /// The computer may have moved on since this book was loaded: opened from
  /// here it asks about that, as it does from its card (#215).
  void _open(BuildContext context) {
    unawaited(c.recheckDesktop());
    unawaited(showPlayer(context, c));
  }

  /// When Play has something to ask, the player opens with the question.
  Future<void> _togglePlay(BuildContext context) async {
    if (c.playing) return c.pause();
    if (await c.playOrAsk()) return;
    if (context.mounted && (ModalRoute.of(context)?.isCurrent ?? true)) {
      await showPlayer(context, c);
    }
  }

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final tt = Theme.of(context).textTheme;
    String sub() {
      final chapter = c.chapterTitle;
      return (chapter != null && chapter.isNotEmpty && !c.loading)
          ? ownDirection(chapter)
          : miniSubtitle(
              positionMs: c.positionMs,
              playing: c.playing,
              loading: c.loading,
              isStream: c.isStream,
              map: c.map,
              doc: c.knownDoc,
            );
    }

    // One listener on the controller (it ticks ~10 times a second).
    return WhenChanged(
      listenable: c,
      keyOf: () => (
        c.hasPlayed,
        c.durationMs > 0 ? c.positionMs * 1000 ~/ c.durationMs : 0,
        c.playing,
        c.loading,
        c.error,
        sub(),
      ),
      builder: (context) {
        // A book that was only opened (never played) doesn't dock a bar.
        if (!c.hasPlayed) return const SizedBox.shrink();
        final frac = c.durationMs > 0
            ? (c.positionMs / c.durationMs).clamp(0.0, 1.0)
            : 0.0;
        final busy = c.loading && c.error == null;
        // Docked flush and full width above the navigation bar.
        return SafeArea(
          top: false,
          bottom: safeBottom,
          child: Material(
            key: const Key('mini-player'),
            color: cs.surfaceContainerHigh,
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                ProgressLine(
                  key: const Key('mini-progress'),
                  value: frac,
                  size: ProgressSize.edge,
                ),
                InkWell(
                  onTap: () => _open(context),
                  child: ConstrainedBox(
                    constraints: const BoxConstraints(minHeight: 62),
                    child: Padding(
                      padding: const EdgeInsets.fromLTRB(
                        Space.s4,
                        Space.s3,
                        Space.s2,
                        Space.s3,
                      ),
                      child: Row(
                        children: [
                          SizedBox(
                            key: const Key('mini-cover'),
                            width: 48,
                            height: 48,
                            child: CoverImage.id(
                              c.download.docId,
                              width: 48,
                              height: 48,
                            ),
                          ),
                          const SizedBox(width: Space.s6),
                          Expanded(
                            child: Column(
                              mainAxisAlignment: MainAxisAlignment.center,
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                Text(
                                  ownDirection(c.download.docTitle),
                                  key: const Key('mini-title'),
                                  maxLines: 1,
                                  overflow: TextOverflow.ellipsis,
                                  style: tt.titleSmall,
                                ),
                                Text(
                                  sub(),
                                  key: const Key('mini-subtitle'),
                                  maxLines: 1,
                                  overflow: TextOverflow.ellipsis,
                                  style: tt.bodySmall?.copyWith(
                                    color: cs.onSurfaceVariant,
                                  ),
                                ),
                              ],
                            ),
                          ),
                          const DevicesButton(),
                          PlayButton(
                            key: const Key('mini-play-pause'),
                            playing: c.playing,
                            busy: busy,
                            onPressed: c.loading
                                ? null
                                : () => unawaited(_togglePlay(context)),
                          ),
                          IconButton(
                            key: const Key('mini-close'),
                            tooltip: 'Stop',
                            icon: const Icon(Icons.close_rounded),
                            onPressed: host.close,
                          ),
                        ],
                      ),
                    ),
                  ),
                ),
              ],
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
  return [
    formatHms(ms),
    if (ch != null && ch.isNotEmpty) ownDirection(ch),
  ].join(' · ');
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
