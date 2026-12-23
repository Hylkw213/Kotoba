import 'package:flutter/material.dart';

/// Opens a bottom sheet: the app's one way to. It keeps clear of the system
/// bars ([SafeArea]) and, with [maxHeightFactor], never takes more than that
/// share of the screen (the rest scrolls inside [builder]'s content). The
/// sheet's colour, corners and drag handle come from the theme.
/// [seeThrough] leaves the page behind undimmed (a sheet that changes how
/// that page looks); [maxWidth] keeps it narrow on a tablet.
Future<T?> showSheet<T>(
  BuildContext context, {
  required WidgetBuilder builder,
  double? maxHeightFactor,
  bool safeArea = true,
  bool showDragHandle = true,
  bool isScrollControlled = true,
  bool seeThrough = false,
  double? maxWidth,
}) {
  return showModalBottomSheet<T>(
    context: context,
    showDragHandle: showDragHandle,
    isScrollControlled: isScrollControlled,
    barrierColor: seeThrough ? Colors.transparent : null,
    constraints: maxWidth == null ? null : BoxConstraints(maxWidth: maxWidth),
    builder: (ctx) {
      Widget child = builder(ctx);
      if (maxHeightFactor != null) {
        child = ConstrainedBox(
          constraints: BoxConstraints(
            maxHeight: MediaQuery.sizeOf(ctx).height * maxHeightFactor,
          ),
          child: child,
        );
      }
      return safeArea ? SafeArea(child: child) : child;
    },
  );
}
