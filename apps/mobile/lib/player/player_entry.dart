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
Future<void> openPlayer(BuildContext context, Download download) async {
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
  final c = await host.open(download);
  if (fresh) unawaited(c.play()); // opening a book from the list starts it
  if (!context.mounted) return;
  return showPlayer(context, c);
}

/// The Book screen's "Listen now": streams [doc] from the desktop.
Future<void> openStreamPlayer(BuildContext context, DocSummary doc) async {
  final host = Deps.of(context).player;
  if (host == null) return;
  final fresh = host.current?.download.exportId != PlayerHost.streamId(doc.id);
  final c = await host.openStream(doc);
  if (fresh) unawaited(c.play()); // "Listen now" starts listening now
  if (!context.mounted) return;
  return showPlayer(context, c);
}

/// Pushes the full player screen for an already-loaded [controller].
Future<void> showPlayer(BuildContext context, PlayerController controller) {
  return Navigator.of(context).push(
    MaterialPageRoute<void>(
      builder: (_) => PlayerScreen(controller: controller),
    ),
  );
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
Future<void> openSavedParts(BuildContext context, DocSummary doc) =>
    openStreamPlayer(context, doc);
