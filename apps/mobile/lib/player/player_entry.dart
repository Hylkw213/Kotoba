import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../app.dart';
import '../protocol/models.dart';
import '../storage/download.dart';
import 'player_controller.dart';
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

/// The full player slides up from the bottom edge (the mini player's
/// container expanding) with a fade; with system animations off it is
/// instant. Android's predictive back gesture drives the same animation
/// backwards, so the swipe previews the slide-down it commits to
/// ([PlayerBackGesture]).
Route<void> playerRoute(PlayerController controller) =>
    slideUpPlayerRoute(PlayerScreen(controller: controller));

/// [playerRoute]'s route around any [page] (tests use a stand-in page).
@visibleForTesting
PageRoute<void> slideUpPlayerRoute(Widget page) {
  late final PageRoute<void> route;
  route = PageRouteBuilder<void>(
    settings: const RouteSettings(name: 'player'),
    pageBuilder: (_, _, _) => PlayerBackGesture(route: route, child: page),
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
  return route;
}

/// Android predictive back for the player route. Flutter's
/// `PredictiveBackPageTransitionsBuilder` brings its own transition, which
/// would stack on the slide-up; instead this hands the gesture's progress to
/// the route itself (as that builder does), so the route's own transition
/// plays backwards under the finger: commit finishes the pop, cancel slides
/// the player back up. Only while the player is the top route and may pop.
class PlayerBackGesture extends StatefulWidget {
  const PlayerBackGesture({
    super.key,
    required this.route,
    required this.child,
  });

  final PageRoute<void> route;
  final Widget child;

  @override
  State<PlayerBackGesture> createState() => _PlayerBackGestureState();
}

class _PlayerBackGestureState extends State<PlayerBackGesture>
    with WidgetsBindingObserver {
  bool _active = false;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  @override
  bool handleStartBackGesture(PredictiveBackEvent backEvent) {
    final route = widget.route;
    if (backEvent.isButtonEvent ||
        !route.isCurrent ||
        !route.popGestureEnabled) {
      return false;
    }
    _active = true;
    route.handleStartBackGesture(progress: 1 - backEvent.progress);
    return true;
  }

  @override
  void handleUpdateBackGestureProgress(PredictiveBackEvent backEvent) {
    if (_active) {
      widget.route.handleUpdateBackGestureProgress(
        progress: 1 - backEvent.progress,
      );
    }
  }

  @override
  void handleCancelBackGesture() {
    if (!_active) return;
    _active = false;
    widget.route.handleCancelBackGesture();
  }

  @override
  void handleCommitBackGesture() {
    if (!_active) return;
    _active = false;
    widget.route.handleCommitBackGesture();
  }

  @override
  Widget build(BuildContext context) => widget.child;
}

/// Pushes the full player screen for an already-loaded [controller].
/// Not one already closed (another book was opened while it loaded).
Future<void> showPlayer(BuildContext context, PlayerController controller) {
  if (controller.isClosed) return Future<void>.value();
  Deps.maybeOf(context)?.player?.inFront(controller);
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

/// Opens [c]'s book again in another prepared voice (see
/// [PlayerHost.reopen]); the new player takes the place of the old one's
/// screen, without a transition.
Future<void> reopenPlayer(
  NavigatorState nav,
  Route<dynamic> route,
  PlayerHost host,
  PlayerController c,
) async {
  final n = await host.reopen(c);
  if (nav.mounted && route.isActive) {
    nav.replace(oldRoute: route, newRoute: playerRoute(n));
  } else {
    await host.dropPreview(n);
  }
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
