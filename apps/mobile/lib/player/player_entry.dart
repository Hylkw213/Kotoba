import 'dart:async';

import 'package:flutter/material.dart';

import '../deps.dart';
import '../protocol/models.dart';
import '../storage/download.dart';
import 'player_host.dart';
import 'player_screen.dart';

/// A downloaded file's "Play": loads [download] into the player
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
  // The player opens at once and shows the book loading: on a slow
  // connection that takes seconds, which a tap must not sit through.
  final c = await host.openStream(
    doc,
    preview: !autoplay,
    waitForLoad: autoplay,
  );
  if (fresh && autoplay) unawaited(c.play());
  if (!context.mounted) return;
  return showPlayer(context, c);
}

/// Closes the player when what it has open is [deleted] from the phone (its
/// file or saved parts are about to go).
Future<void> closeDeleted(
  PlayerHost? host,
  bool Function(Download d) deleted,
) async {
  if (host == null) return;
  final preview = host.preview;
  if (preview != null && deleted(preview.download)) {
    await host.dropPreview(preview);
  }
  final current = host.current;
  if (current != null && deleted(current.download)) await host.close();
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
