import 'dart:async';

import 'package:flutter/material.dart';

import '../app.dart';
import '../protocol/models.dart';
import '../storage/download.dart';
import 'player_controller.dart';
import 'player_host.dart';
import 'player_screen.dart';

/// The Downloads screen's "Play" action: loads [download] into the player
/// (playback continues in the background) and pushes the player screen.
/// [autoplay] false opens the book where you left off, paused (a tap in
/// the Library); true starts it right away.
Future<void> openPlayer(
  BuildContext context,
  Download download, {
  bool autoplay = true,
}) async {
  final host = Deps.of(context).player;
  if (host == null) {
    await Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => Scaffold(
          appBar: AppBar(title: Text(download.docTitle)),
          body: const Center(child: Text('Player unavailable')),
        ),
      ),
    );
    return;
  }
  final fresh = host.current?.download.exportId != download.exportId;
  final c = await host.open(download, preview: !autoplay);
  if (fresh && autoplay) unawaited(c.play());
  if (!context.mounted) return;
  return showPlayer(context, c);
}

/// The Book screen's "Listen now": streams [doc] from the desktop.
Future<void> openStreamPlayer(
  BuildContext context,
  DocSummary doc, {
  bool autoplay = true,
}) async {
  final host = Deps.of(context).player;
  if (host == null) return;
  final fresh = host.current?.download.exportId != PlayerHost.streamId(doc.id);
  final c = await host.openStream(doc, preview: !autoplay);
  if (fresh && autoplay) unawaited(c.play());
  if (!context.mounted) return;
  return showPlayer(context, c);
}

/// The full player slides up from the bottom edge (the mini player's
/// container expanding) with a fade; with system animations off it is
/// instant.
Route<void> playerRoute(PlayerController controller) {
  return PageRouteBuilder<void>(
    settings: const RouteSettings(name: 'player'),
    pageBuilder: (_, _, _) => PlayerScreen(controller: controller),
    transitionDuration: const Duration(milliseconds: 300),
    reverseTransitionDuration: const Duration(milliseconds: 250),
    transitionsBuilder: (context, animation, secondary, child) {
      if (MediaQuery.disableAnimationsOf(context)) return child;
      final curved = CurvedAnimation(
        parent: animation,
        curve: Curves.easeOutCubic,
        reverseCurve: Curves.easeInCubic,
      );
      return FadeTransition(
        opacity: curved,
        child: SlideTransition(
          position: Tween<Offset>(
            begin: const Offset(0, 0.08),
            end: Offset.zero,
          ).animate(curved),
          child: child,
        ),
      );
    },
  );
}

/// Pushes the full player screen for an already-loaded [controller].
Future<void> showPlayer(BuildContext context, PlayerController controller) {
  return Navigator.of(context).push(playerRoute(controller));
}

/// "Try again" after the player failed to open: closes the failed player,
/// opens the same book again and swaps the screen for the new one.
Future<void> retryPlayer(BuildContext context, PlayerController failed) async {
  final host = Deps.maybeOf(context)?.player;
  if (host == null) return;
  final nav = Navigator.of(context);
  final doc = failed.knownDoc;
  final wasPreview = host.preview == failed;
  if (wasPreview) {
    await host.dropPreview(failed);
  } else {
    await host.close();
  }
  final c = failed.isStream && doc != null
      ? await host.openStream(doc, preview: wasPreview)
      : await host.open(failed.download, preview: wasPreview);
  if (c.error == null) unawaited(c.play());
  if (!nav.mounted) return;
  unawaited(nav.pushReplacement(playerRoute(c)));
}

/// The stand-in [Download] a streamed (or chunk-by-chunk saved) book plays
/// under: its listening position is kept under [PlayerHost.streamId].
Download streamDownloadFor(DocSummary doc) => Download(
  exportId: PlayerHost.streamId(doc.id),
  docId: doc.id,
  docTitle: doc.title,
  format: 'stream',
  filename: '',
  path: '',
  sizeBytes: 0,
  downloadedAt: DateTime.fromMillisecondsSinceEpoch(0),
);

/// Plays a book saved chunk by chunk: from the phone as far as it is saved,
/// then from the computer when it is reachable.
Future<void> openSavedParts(
  BuildContext context,
  DocSummary doc, {
  bool autoplay = true,
}) => openStreamPlayer(context, doc, autoplay: autoplay);
