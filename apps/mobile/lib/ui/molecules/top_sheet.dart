import 'package:flutter/material.dart';

/// Opens a page that slides down from the top of the screen and goes back
/// up when closed (the computer's books, under its name in the Library's
/// bar, #344). It covers the screen; [builder]'s page gives its own way to
/// close (back works too).
Future<T?> showTopSheet<T>(
  BuildContext context, {
  required WidgetBuilder builder,
}) => Navigator.of(context).push<T>(
  PageRouteBuilder<T>(
    transitionDuration: const Duration(milliseconds: 300),
    reverseTransitionDuration: const Duration(milliseconds: 250),
    pageBuilder: (ctx, _, _) => builder(ctx),
    transitionsBuilder: (_, animation, _, child) => SlideTransition(
      position: Tween(begin: const Offset(0, -1), end: Offset.zero).animate(
        CurvedAnimation(
          parent: animation,
          curve: Curves.easeOutCubic,
          reverseCurve: Curves.easeInCubic,
        ),
      ),
      child: child,
    ),
  ),
);
