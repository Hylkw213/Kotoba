import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

/// The route the player's page opens in, around any [page].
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
