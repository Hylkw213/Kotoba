import 'package:flutter/material.dart';
import '../../theme/tokens.dart';

/// A notice across the screen: an icon, what is going on and at most one
/// action. [isError] draws it in the error colours. [edgeToEdge] runs it the
/// full width with square corners (under an app bar); otherwise it is an
/// inset, rounded card (in the player). Announced when it appears.
class NoticeBanner extends StatelessWidget {
  const NoticeBanner({
    super.key,
    required this.message,
    this.icon,
    this.isError = false,
    this.edgeToEdge = false,
    this.actionLabel,
    this.onAction,
    this.actionKey = const Key('banner-action'),
  });

  final String message;
  final IconData? icon;
  final bool isError;
  final bool edgeToEdge;
  final String? actionLabel;
  final VoidCallback? onAction;
  final Key actionKey;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final bg = isError ? cs.errorContainer : cs.surfaceContainerHigh;
    final fg = isError ? cs.onErrorContainer : cs.onSurface;
    final row = Row(
      children: [
        if (icon != null) ...[
          Icon(icon, color: fg, size: 20),
          const SizedBox(width: Space.s6),
        ],
        Expanded(
          child: Text(
            message,
            style: Theme.of(context).textTheme.bodyMedium?.copyWith(color: fg),
          ),
        ),
        if (actionLabel != null)
          TextButton(
            key: actionKey,
            style: TextButton.styleFrom(
              foregroundColor: fg,
              minimumSize: const Size(48, 48),
            ),
            onPressed: onAction,
            child: Text(actionLabel!),
          ),
      ],
    );
    return Semantics(
      liveRegion: true,
      child: edgeToEdge
          ? Material(
              color: bg,
              child: Padding(
                padding: const EdgeInsets.symmetric(
                  horizontal: Space.s7,
                  vertical: Space.s4,
                ),
                child: row,
              ),
            )
          : Container(
              margin: const EdgeInsets.fromLTRB(
                Space.s7,
                Space.s2,
                Space.s7,
                Space.s2,
              ),
              padding: const EdgeInsets.fromLTRB(
                Space.s7,
                Space.s4,
                Space.s4,
                Space.s4,
              ),
              decoration: BoxDecoration(
                color: bg,
                borderRadius: BorderRadius.circular(Radii.xl),
              ),
              child: row,
            ),
    );
  }
}
