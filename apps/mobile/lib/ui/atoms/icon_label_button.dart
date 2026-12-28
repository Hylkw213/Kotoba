import 'package:flutter/material.dart';
import '../../theme/tokens.dart';

/// An icon over a short label, quiet until [active]: the full player's
/// action row (speed, chapters, sleep, bookmark).
///
/// That row is always on screen, so a changed speed or a running sleep
/// timer shows in its label instead of hiding behind a menu.
class IconLabelButton extends StatelessWidget {
  const IconLabelButton({
    super.key,
    required this.icon,
    required this.label,
    required this.onPressed,
    this.semanticsLabel,
    this.active = false,
  });

  final Widget icon;
  final String label;
  final String? semanticsLabel;
  final VoidCallback? onPressed;

  /// Not the default (a speed other than 1.0x, a running timer): drawn in
  /// onSurface instead of onSurfaceVariant.
  final bool active;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final color = active ? cs.onSurface : cs.onSurfaceVariant;
    return TextButton(
      onPressed: onPressed,
      style: TextButton.styleFrom(
        foregroundColor: color,
        minimumSize: const Size(64, 48),
        padding: const EdgeInsets.symmetric(
          horizontal: Space.s2,
          vertical: Space.s2,
        ),
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(Radii.lg),
        ),
      ),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          IconTheme.merge(
            data: IconThemeData(size: 20, color: color),
            child: icon,
          ),
          const SizedBox(height: Space.s1),
          Text(
            label,
            semanticsLabel: semanticsLabel,
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
            style: Theme.of(context).textTheme.labelMedium?.copyWith(
              color: color,
              fontFeatures: const [FontFeature.tabularFigures()],
            ),
          ),
        ],
      ),
    );
  }
}
